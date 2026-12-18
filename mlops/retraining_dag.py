"""Team DAG factory. Both model paths use one snapshot, quality attempt and replay cutoff."""
import math
import os
from time import monotonic, sleep
from datetime import datetime, timezone
from functools import cached_property
from importlib import import_module

from airflow.sdk import DAG, get_current_context, task
from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.steps import load_targets


def _read_serving_version(name, *, timeout=30):
    """Read the serving snapshot with the same token as internal API callers."""
    import json
    from pathlib import Path
    from urllib.parse import urlsplit
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    if name not in ("rec_model", "conversion_model"):
        raise ValueError("Unsupported serving model")
    base = os.environ["MODEL_VERSION_API"].rstrip("/")
    parsed = urlsplit(base)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ValueError("Invalid model version API address")
    token_file = os.environ.get("MODEL_VERSION_TOKEN_FILE", "/run/secrets/recommendation_token")
    token = Path(token_file).read_text(encoding="utf-8").strip()
    if not token or not token.isascii() or any(char.isspace() for char in token):
        raise ValueError("Invalid internal model version token")
    request = Request(base + "/internal/model-version/" + name,
                      headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    # Never forward the internal token to a redirect target.
    with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        return json.load(response)


class PublishingWorker:
    def __init__(self, training):
        self.training = training

    def __getattr__(self, method):
        return getattr(self.training, method)

    def release_candidate(self, context, candidate):
        from ml.trial_registry import candidate_lock
        from mlops.model_versions import configured_publisher
        p = configured_publisher(context["model"])
        with candidate_lock(p.bucket, p.registered, context["run_id"]):
            p.release_owned_candidate(context["run_id"], candidate)

    def serving_validation_passed(self, context, candidate):
        from mlops.model_versions import configured_publisher
        p = configured_publisher(context["model"])
        intent = p.current().get("publication", {}).get("intent", {})
        if intent.get("run_id") == context["run_id"] and (
            (intent.get("action") == "promote" and intent.get("target_version") == candidate)
            or (intent.get("action") == "rollback" and intent.get("expected") == candidate)
        ):
            return True  # Resume publication and health checking after a committed pointer.
        return self.training.serving_validation_passed(context, candidate)

    def switch(self, context, candidate):
        from mlops.model_versions import configured_publisher
        publisher = configured_publisher(context["model"])
        old = context["current_version"]
        # If apply was retried after its own completed rollback, leave that rollback in place.
        last = publisher.current().get("publication", {}).get("intent", {})
        if (last.get("action"), last.get("run_id"), last.get("expected"), last.get("target_version")) == (
            "rollback", context["run_id"], candidate, old
        ):
            return old
        publisher.change("promote", context["run_id"], old, trial_id=context["run_id"],
                         live_feature=self.training.live_feature_version(context), target_version=candidate)
        return old

    def rollback(self, context, candidate, previous):
        from mlops.model_versions import configured_publisher
        configured_publisher(context["model"]).change(
            "rollback", context["run_id"], candidate, target_version=previous,
            live_feature=self.training.live_feature_version(context))
        # A restored pointer is not yet proof that the API reloaded the old bundle.
        # Keep the failed candidate as the temporary API version allowed while polling.
        rollback_context = {**context, "current_version": candidate}
        if self.serving_version_is_healthy(rollback_context, previous) is not True:
            raise RuntimeError(
                "Rollback API did not confirm the previous model version and bundle checksum"
            )

    def serving_version_is_healthy(self, context, candidate):
        """Wait for the API's periodic reload while this candidate still owns publication."""
        from urllib.error import HTTPError, URLError
        from mlops.model_versions import configured_publisher

        wait = float(os.environ.get("MODEL_VERSION_WAIT_SECONDS", "30"))
        interval = float(os.environ.get("MODEL_VERSION_POLL_SECONDS", "1"))
        if not all(math.isfinite(value) and value > 0 for value in (wait, interval)):
            raise ValueError("Model version wait and poll intervals must be finite and positive")
        name = context["model"]
        publisher = configured_publisher(name)
        deadline = monotonic() + wait
        previous = context.get("current_version")

        def published_candidate():
            pointer = publisher.current()
            production = publisher.registry.get_model_version_by_alias(publisher.registered, "production")
            if (pointer.get(publisher.version_field) != candidate
                    or production.tags.get("deploy_version") != candidate
                    or not pointer.get("bundle_sha256")
                    or pointer.get("bundle_sha256") != production.tags.get("bundle_sha256")
                    or str(production.version) != pointer.get("mlflow_version")):
                return None
            return pointer

        while True:
            # A rollback or another publisher must not be mistaken for slow API refresh.
            if deadline - monotonic() <= 0:
                return False
            pointer = published_candidate()
            if pointer is None:
                return False
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            try:
                result = _read_serving_version(name, timeout=min(5, remaining))
            except HTTPError as error:
                if error.code not in (408, 429, 500, 502, 503, 504):
                    raise
                result = None
            except (URLError, TimeoutError, ConnectionError):
                result = None
            if result is not None:
                if not isinstance(result, dict) or result.get("is_fallback") is True:
                    return False
                actual = result.get(f"{name}_version")
                if actual == candidate:
                    confirmed = published_candidate()
                    return (confirmed is not None and monotonic() < deadline
                            and result.get("bundle_sha256") == confirmed["bundle_sha256"])
                # A fully identified old bundle may still be loaded until the next poll.
                # Calls without a previous version remain a single-snapshot check.
                if (previous is None or actual != previous or not result.get("bundle_sha256")):
                    return False
            if previous is None:
                return False
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            sleep(min(interval, remaining))


def shared_dag(training_worker, *, dag_id="common_model_retraining", targets=None):
    from ml.retraining.quality_inputs import load_quality_audit

    with DAG(dag_id, schedule=None, catchup=False, max_active_runs=1, max_active_tasks=1,
             start_date=datetime(2019, 11, 1, tzinfo=timezone.utc)) as dag:
        @task
        def request():
            run = get_current_context()["dag_run"]
            spec = run.conf
            if not isinstance(spec, dict) or run.run_id != spec.get("run_id"):
                raise ValueError("The Airflow run ID must match the ML request's run_id")
            return spec

        @task
        def quality(spec):
            import boto3
            return load_quality_audit(boto3.client("s3"), os.environ["MODEL_BUCKET"], spec)

        @task
        def model_request(spec, model):
            overrides = spec["models"][model]
            if set(overrides) - {"current_version", "evaluation_period_utc", "code_version"}:
                raise ValueError("Model overrides may not change the shared snapshot or replay cutoff")
            return {**{k: v for k, v in spec.items() if k != "models"}, **overrides, "model": model}

        spec = request()
        audit = quality(spec)
        worker = PublishingWorker(training_worker)
        policy = load_targets() if targets is None else targets
        for model in ("conversion_model", "rec_model"):
            add_model_tasks(model, model_request(spec, model), audit, policy, worker, release_candidate=worker.release_candidate)
    return dag


class _TaskWorker:
    """Resolve and reuse the worker only when a task calls a training method."""

    def __init__(self, factory_path):
        self.module, self.function = factory_path.split(":")
        if not self.module or not self.function:
            raise ValueError("Expected a training worker module:factory")

    @cached_property
    def instance(self):
        return getattr(import_module(self.module), self.function)()

    def __getattr__(self, method):
        # Introspection and copying during DAG serialization must not load the trainer.
        if method.startswith("_"):
            raise AttributeError(method)
        return getattr(self.instance, method)


def configured_dag(factory_path):
    return shared_dag(_TaskWorker(factory_path))
