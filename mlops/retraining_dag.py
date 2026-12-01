"""Team DAG factory. Both model paths use one snapshot, quality attempt and replay cutoff."""
import os
from datetime import datetime, timezone
from importlib import import_module

from airflow.sdk import DAG, get_current_context, task
from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.steps import load_targets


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

    def serving_version_is_healthy(self, context, candidate):
        from urllib.request import urlopen
        import json
        from mlops.model_versions import configured_publisher
        name = context["model"]
        url = os.environ["MODEL_VERSION_API"].rstrip("/") + "/internal/model-version/" + name
        with urlopen(url, timeout=30) as response:
            result = json.load(response)
        publisher = configured_publisher(name)
        pointer = publisher.current()
        production = publisher.registry.get_model_version_by_alias(publisher.registered, "production")
        return (result[f"{name}_version"] == pointer[publisher.version_field] == production.tags["deploy_version"] == candidate
                and result["bundle_sha256"] == pointer["bundle_sha256"] == production.tags["bundle_sha256"]
                and str(production.version) == pointer["mlflow_version"])


def shared_dag(training_worker, *, dag_id="common_model_retraining", targets=None):
    from mlops.quality_publication import load_audit

    with DAG(dag_id, schedule=None, catchup=False, max_active_runs=1, max_active_tasks=1,
             start_date=datetime(2019, 11, 1, tzinfo=timezone.utc)) as dag:
        @task
        def request():
            run = get_current_context()["dag_run"]
            spec = run.conf
            if run.run_id != spec["run_id"]:
                raise ValueError("Trigger the DAG with the frozen replay run ID")
            return spec

        @task
        def quality(spec):
            import boto3
            return load_audit(boto3.client("s3"), os.environ["MODEL_BUCKET"], spec)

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


def configured_dag(factory_path):
    module, function = factory_path.split(":")
    return shared_dag(getattr(import_module(module), function)())
