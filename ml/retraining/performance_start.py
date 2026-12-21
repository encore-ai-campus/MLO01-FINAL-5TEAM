"""Prepare a paired request and submit it only through the explicit decline entry point."""

import json

from ml.retraining.cutoff_inputs import artifact_path, prepare_cutoff_request
from ml.retraining.performance_decline import review_performance
from ml.retraining.steps import load_targets, utc
from ml.rec_model.serving_selection import MODES


TRIGGER = "performance_decline"
DECLINE_DAG = "performance_decline_retraining"


def performance_gate(request, targets):
    """Repeat at worker entry. A request cannot set thresholds or supply a pass flag."""
    policy = targets.get("T-DRIFT-01")
    if not isinstance(policy, dict) or set(policy) != {
        "baseline_ndcg", "drop_fraction", "period_seconds", "minimum_requests", "consecutive"
    }:
        raise ValueError("No complete T-DRIFT-01 in the shared policy")
    evidence = request.get("performance_input")
    if (request.get("trigger") != TRIGGER or not isinstance(evidence, dict)
            or set(evidence) != {"report", "rec_model_version", "retriever_version", "ranking_mode"}
            or "input_format" in request or "frozen_input" in request):
        raise ValueError("Expected a replay performance report and deployed model identity")
    artifact_path(evidence["report"])
    scope = {k: evidence[k] for k in ("rec_model_version", "retriever_version", "ranking_mode")}
    if scope["ranking_mode"] not in MODES:
        raise ValueError("Unexpected recommendation ranking mode")
    # The purchase projection only contains the purchase version. The common request and
    # recommendation projection must both match, before either prepare can release training.
    if "models" in request or request.get("model") == "rec_model":
        active = request["models"]["rec_model"] if "models" in request else request
        if scope["rec_model_version"] != active.get("current_version", request.get("current_version")):
            raise ValueError("The evaluated model differs from the current recommendation version")
    result = review_performance(evidence["report"], scope={**scope, "replay_run_id": request["replay_run_id"]},
                                cutoff_utc=request["cutoff_utc"], policy=policy)
    previous = request.get("previous_cutoff_utc")
    if previous is not None and result["trigger"] and utc(result["end_utc"]) <= utc(previous):
        raise ValueError("The decline window was already covered by an earlier cutoff")
    return result


def verify_current_bundle(evidence, recommendation):
    """A valid performance report cannot trigger a different deployed policy."""
    current = recommendation.get("current_bundle")
    if (not isinstance(current, dict) or current.get("version") != evidence["rec_model_version"]
            or current.get("retriever_version") != evidence["retriever_version"]
            or current.get("mode") != MODES[evidence["ranking_mode"]]):
        raise ValueError("Performance report differs from the current bundle")


def verify_pinned_request(request, original, recommendation):
    """Both workers must use the trigger and report fixed in the purchase manifest."""
    if request.get("trigger") != TRIGGER or original.get("trigger") != TRIGGER:
        raise ValueError("Performance trigger differs from the pinned request")
    evidence = request.get("performance_input")
    if not isinstance(evidence, dict):
        raise ValueError("Missing pinned performance evidence")
    verify_current_bundle(evidence, recommendation)
    if any(request.get(key) != original.get(key)
           for key in ("performance_input", "previous_cutoff_utc", "mode")):
        raise ValueError("Performance evidence or schedule differs from the pinned request")


def prepare_decline_request(request, sources, s3, bucket, *, targets=None):
    """Return no request on a negative decision. Successful output still needs the common scheduler."""
    targets = load_targets() if targets is None else targets
    decision = performance_gate(request, targets)
    if not decision["trigger"]:
        return {"decision": decision, "request": None}
    common = prepare_cutoff_request(request, sources, s3, bucket, targets=targets)
    return {"decision": decision, "request": common}


def submit_decline_request(request, sources, s3, bucket, *, client):
    """Use the authenticated Airflow client only after both input checks pass."""
    if request.get("run_id") == request.get("replay_run_id"):
        raise ValueError("Training and replay run IDs must differ")
    prepared = prepare_decline_request(request, sources, s3, bucket)
    conf = prepared["request"]
    if conf is None:
        return {**prepared, "delivery": None}

    run_id = conf["run_id"]
    path = f"/api/v2/dags/{DECLINE_DAG}/dagRuns"
    response = client.post(path, json={"dag_run_id": run_id, "logical_date": None, "conf": conf})
    existing = response.status_code == 409
    if existing:
        # A previous submission may have succeeded even if its response was lost.
        response = client.get(f"{path}/{run_id}")
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Airflow decline request {run_id} returned HTTP {response.status_code}")
    run = response.json()
    if (not isinstance(run, dict) or run.get("dag_id") != DECLINE_DAG or run.get("dag_run_id") != run_id
            or run.get("state") not in ("queued", "running", "success")
            or json.dumps(run.get("conf"), sort_keys=True, allow_nan=False)
            != json.dumps(conf, sort_keys=True, allow_nan=False)):
        raise ValueError(f"Cannot confirm matching Airflow decline run {run_id}")
    delivery = {"dag_id": DECLINE_DAG, "dag_run_id": run_id, "state": run["state"], "existing": existing}
    return {**prepared, "delivery": delivery}
