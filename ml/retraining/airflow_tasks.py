"""Attach model-owned tasks to the infra-owned Airflow 3 DAG."""

import json
import os
from hashlib import sha256

from ml.retraining.resource_usage import record_stage
from ml.retraining.steps import (
    conversion_run_decision, conversion_window, recommendation_decision, recommendation_window, run_inputs,
    replay_identity, utc, validate_training_input,
)


def isolated_run(run_id):
    """Load the mandatory trial guard in the task worker, outside DAG parsing."""
    from ml.retraining.feature_trial import isolated_run as check_run
    return check_run(run_id)


def legacy_replay_approval(key, raw, frozen, selected, replay):
    """Build the exact immutable object shared by the offline command and the worker."""
    from ml.conversion_model.models.logistic.bundle_registry import encode

    legacy = json.loads(raw)
    if (not isinstance(legacy, dict) or set(legacy) != {"request", "selection"}
            or not isinstance(legacy["request"], dict) or not isinstance(legacy["selection"], dict)):
        raise ValueError("Expected an immutable legacy training claim")
    old = legacy["request"]
    if ("replay_run_id" in old or "replay_run_id" in legacy["selection"]
            or old.get("model") != frozen["model"]
            or utc(old["cutoff_utc"]) != utc(frozen["cutoff_utc"])
            or not isinstance(old.get("run_id"), str) or not old["run_id"]
            or old["run_id"] == frozen["run_id"]):
        raise ValueError("Legacy training identity cannot be relabelled as a replay")
    base, filename = key.rsplit("/", 1)
    approval_key = f"{base}/legacy-replay-approvals/{replay}/{filename}"
    expected = encode({
        "format": "legacy-replay-approval-v1", "legacy_key": key,
        "legacy_sha256": sha256(raw).hexdigest(), "model": frozen["model"],
        "replay_run_id": replay, "run_id": frozen["run_id"],
        "request_selection_sha256": sha256(encode({"request": frozen, "selection": selected})).hexdigest(),
    })
    return approval_key, expected


def _check_legacy_replay_approval(client, bucket, key, frozen, selected, replay):
    """Read an independently published, exact approval; never mint or migrate it."""
    from ml.trial_registry import object_bytes

    raw, _ = object_bytes(client, bucket, key)
    approval_key, expected = legacy_replay_approval(key, raw, frozen, selected, replay)
    try:
        approved, _ = object_bytes(client, bucket, approval_key)
    except client.exceptions.ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {"NoSuchKey", "NotFound"}:
            raise
        raise ValueError("Missing explicit legacy replay approval") from exc
    if approved != expected:
        raise ValueError("Legacy replay approval differs from the exact training request")
    return raw


def cutoff_identity(context, selected):
    """Use one key and UTC representation for preview, publication and training."""
    model = context["model"]
    if model not in {"conversion_model", "rec_model"}:
        raise ValueError("Unknown model")
    cutoff = utc(context["cutoff_utc"]).isoformat()
    prefix = os.environ["MODEL_PREFIX"].strip("/")
    bucket = os.environ["MODEL_BUCKET"]
    if not prefix or not bucket.strip():
        raise ValueError("Expected the existing shared model bucket and prefix")
    frozen = {**context, "cutoff_utc": cutoff}
    if frozen.get("previous_cutoff_utc") is not None:
        frozen["previous_cutoff_utc"] = utc(frozen["previous_cutoff_utc"]).isoformat()
    replay = replay_identity(context, selected)
    key = f"{prefix}/{model}/training-cutoffs/{cutoff}.json"
    return bucket, key, frozen, replay


def claim_training_cutoff(context, selected):
    """Bind a model/cutoff to one ML run using the existing immutable object writer.

    This is training evidence, not a new scheduler or publication lock. The shared
    DAG still serializes tasks; retries of this run reuse its verified candidate.
    """
    import boto3
    from ml.conversion_model.models.logistic.bundle_registry import encode
    from ml.trial_registry import ExistingObjectConflict, object_bytes, put_once

    bucket, key, frozen, replay = cutoff_identity(context, selected)
    # Preserve the format guard and legacy claims. A specific, independently
    # published approval may permit coexistence, never implicit migration.
    client = boto3.client("s3")
    legacy_key, legacy_raw = key, None
    if replay is not None:
        try:
            put_once(client, bucket, key, encode({"format": "replay-scoped-v1"}))
        except ExistingObjectConflict:
            legacy_raw = _check_legacy_replay_approval(client, bucket, key, frozen, selected, replay)
        base, filename = key.rsplit("/", 1)
        key = f"{base}/replays/{replay}/{filename}"
    # Changing the training run/snapshot/sample within one replay cannot bypass
    # the immutable model/cutoff claim. The publishing prefix stays unchanged.
    put_once(client, bucket, key, encode({"request": frozen, "selection": selected}))
    if legacy_raw is not None and object_bytes(client, bucket, legacy_key)[0] != legacy_raw:
        raise ValueError("Legacy training claim changed; stop without overwriting records")


def require_both_preparations(selected):
    """Link only the two ML groups when they share an Airflow DAG.

    A serial executor does not imply that a failed preparation blocks its
    sibling. Install both cross-dependencies when the second group is built.
    """
    operator = getattr(selected, "operator", None)
    if operator is None:
        return  # Direct Python invocation without an Airflow graph.
    tasks = operator.dag.task_dict
    if {"conversion_model.prepare", "rec_model.prepare"} <= tasks.keys():
        tasks["conversion_model.train"].set_upstream(tasks["rec_model.prepare"])
        tasks["rec_model.relations"].set_upstream(tasks["conversion_model.prepare"])


def add_model_tasks(model, request, audit, targets, worker, *, release_candidate=None, claim_cutoff=None):
    """Build one model path. request/audit can be upstream XComs. worker's methods run in the task worker."""
    from airflow.sdk import get_current_context, task, task_group

    if model not in {"rec_model", "conversion_model"}:
        raise ValueError("Unknown model")

    @task_group(group_id=model)
    def path():
        @task
        def gate(spec, quality, policy):
            isolated_run(spec.get("run_id"))
            if spec["model"] != model:
                raise ValueError("Request belongs to a different model")
            if get_current_context()["dag"].max_active_runs != 1:
                raise ValueError("The shared DAG must have max_active_runs=1")
            if model == "conversion_model":
                conversion_window(spec["cutoff_utc"], spec.get("evaluation_period_utc"))
            from ml.retraining.model_inputs import model_run_inputs
            return model_run_inputs(spec, quality, policy)

        @task
        @record_stage('prepare')
        def prepare(context):
            if isolated_run(context.get("run_id")):
                from ml.retraining.feature_trial import check_baseline
                check_baseline(context)
            selected = validate_training_input(context, worker.training_input(context))
            # The isolated scheduler fixture supplies a no-I/O claim; the shared
            # team DAG uses the immutable S3 evidence writer by default.
            (claim_training_cutoff if claim_cutoff is None else claim_cutoff)(context, selected)
            return selected

        @task
        @record_stage('relations')
        def relations(context, selected):
            isolated_run(context.get("run_id"))
            from ml.retraining.retry_policy import run_relation_task
            return run_relation_task(worker, context, selected)

        @task
        @record_stage('train')
        def train(context, selected, retriever):
            isolated_run(context.get("run_id"))
            candidate = worker.train(context, selected, retriever)
            if not isinstance(candidate, str) or not candidate or candidate == context["current_version"]:
                raise ValueError("Expected a distinct candidate version")
            return candidate

        @task
        @record_stage('compare')
        def compare(context, candidate):
            isolated_run(context.get("run_id"))
            report = worker.compare(context, candidate)
            if (report.get("current_version"), report.get("candidate_version"), report.get("run_id")) != (
                    context["current_version"], candidate, context["run_id"]):
                raise ValueError("Evaluation refers to a different run or bundle")
            if model == "conversion_model":
                decision = conversion_run_decision(
                    report, context["targets"], cutoff_utc=context["cutoff_utc"],
                    evaluation_period=context["evaluation_period_utc"],
                    model_versions={"current": context["current_version"], "candidate": candidate},
                )
            else:
                recommendation_window(context, report["evaluation_period_utc"])
                decision = recommendation_decision(report, context["targets"])
            return {"decision": decision, "candidate": candidate}

        @task
        @record_stage('register')
        def register(context, result):
            isolated_run(context.get("run_id"))
            if result["decision"] == "candidate":
                from ml.retraining.retry_policy import MissingRecommendationProbe, run_registration_task
                try:
                    if model == "rec_model" and not callable(getattr(worker, "published_recommendation_passed", None)):
                        raise MissingRecommendationProbe
                    run_registration_task(worker, context, result["candidate"])
                except MissingRecommendationProbe:
                    print("ML_SERVICE_CHECK " + json.dumps({
                        "run_id": context["run_id"], "model": model,
                        "candidate_version": result["candidate"], "status": "defer",
                        "stage": "register", "reason": "missing_recommendation_probe",
                    }, sort_keys=True))
                    return {**result, "decision": "defer"}
            return result

        @task(retries=2, retry_delay=10)
        @record_stage('apply')
        def apply(context, result):
            isolated = isolated_run(context.get("run_id"))
            if result["decision"] != "candidate":
                if release_candidate:
                    release_candidate(context, result["candidate"])
                return result["decision"]
            candidate = result["candidate"]
            # A successful offline decision makes a candidate eligible for validation.
            try:
                passed = worker.serving_validation_passed(context, candidate) is True
            except (json.JSONDecodeError, UnicodeDecodeError):
                # Local evidence decoding is handled at its source. The publisher
                # may be reading current.json after a committed switch.
                raise
            except (KeyError, TypeError, ValueError, FileNotFoundError) as error:
                # Evidence can fail before the service adapter is entered (or
                # while a configured worker is constructed). Do not publish;
                # release only this run's candidate through the existing owner guard.
                print("ML_SERVICE_CHECK " + json.dumps({
                    "run_id": context["run_id"], "model": context["model"],
                    "candidate_version": candidate, "status": "defer",
                    "stage": "worker_service_validation", "reason": type(error).__name__,
                }, sort_keys=True))
                passed = False
            # A recovered publication intent can bypass the worker preflight. Neither
            # model of the isolated run may ever call switch, even in that case.
            if isolated and passed:
                print("ML_SERVICE_CHECK " + json.dumps({
                    "run_id": context["run_id"], "model": model, "candidate_version": candidate,
                    "status": "defer", "stage": "apply", "reason": "trial_switch_blocked",
                }, sort_keys=True))
            if not passed or isolated:
                if release_candidate:
                    release_candidate(context, candidate)
                return "defer"
            # The publisher verifies the expected old version and is retry-safe for this run ID.
            previous = worker.switch(context, candidate)
            try:
                healthy = worker.serving_version_is_healthy(context, candidate) is True
                if healthy:
                    if model != "rec_model":
                        return "switched"
                    # An apply retry may resume an already committed promotion
                    # with a different worker. Missing proof requires rollback.
                    probe = getattr(worker, "published_recommendation_passed", None)
                    if callable(probe) and probe(context, candidate) is True:
                        return "switched"
            except Exception:
                worker.rollback(context, candidate, previous)
                raise
            worker.rollback(context, candidate, previous)
            return "rolled_back"

        frozen = gate(request, audit, targets)
        selected = prepare(frozen)
        table = relations(frozen, selected) if model == "rec_model" else None
        candidate = train(frozen, selected, table)
        require_both_preparations(selected)
        return apply(frozen, register(frozen, compare(frozen, candidate)))

    return path()
