"""Read-only first-cutoff review. Never create a claim or publish an approval."""
from hashlib import sha256
import json
import os
from tempfile import TemporaryDirectory

from ml.conversion_model.models.logistic.bundle_registry import encode
from ml.retraining.cutoff_inputs import MODELS, checked_pair, verify_selection
from ml.retraining.steps import validate_training_input


def _optional(client, bucket, key):
    from ml.trial_registry import object_bytes

    try:
        return object_bytes(client, bucket, key)[0]
    except client.exceptions.ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "NoSuchKey":
            raise
        return None


def _review(client, prepared):
    from ml.retraining.airflow_tasks import cutoff_identity, legacy_replay_approval

    selected = prepared["selection"]
    bucket, key, frozen, replay = cutoff_identity(prepared["request"], selected)
    if not replay:
        raise ValueError("Missing replay identity")
    base, filename = key.rsplit("/", 1)
    raw = _optional(client, bucket, key)
    owner = _optional(client, bucket, f"{base}/replays/{replay}/{filename}")
    if owner is not None:
        raise ValueError("Existing replay claim: inspect the original run instead of approving again")
    if raw is None or raw == encode({"format": "replay-scoped-v1"}):
        return {"status": "new" if raw is None else "scoped"}
    if "code_version" not in frozen:
        raise ValueError("New legacy review requires a gate request with code_version")
    target, body = legacy_replay_approval(key, raw, frozen, selected, replay)
    plan = {"bucket": bucket, "key": target, "approval": json.loads(body)}
    approved = _optional(client, bucket, target)
    if approved is not None and approved != body:
        raise ValueError("Existing replay approval differs from the exact prepared request")
    if _optional(client, bucket, key) != raw:
        raise ValueError("Legacy claim changed during review")
    return {"status": "review_required" if approved is None else "approved", "prepared": prepared,
            "plan": plan, "review_sha256": sha256(encode(plan)).hexdigest()}


def _prepare(common, model, audit, targets, folder):
    from ml.retraining.model_inputs import model_run_inputs
    from ml.retraining.recommendation_worker import create_worker

    overrides = common["models"][model]
    if set(overrides) - {"current_version", "evaluation_period_utc", "code_version"}:
        raise ValueError("Unexpected model overrides")
    spec = {**{k: v for k, v in common.items() if k != "models"}, **overrides, "model": model}
    context = model_run_inputs(spec, audit, targets)
    worker = create_worker().build(model, common["input_manifests"][model], folder)
    selected = validate_training_input(context, worker.training_input(context))
    return {"request": context, "selection": selected}


def review_first_cutoff(request, client, schedule):
    """Check exact worker selections locally. A ready result concerns legacy claims only."""
    from ml.retraining.quality_inputs import load_quality_audit
    from ml.retraining.steps import load_targets

    from mlops.replay_training import validate_request

    if request.get("previous_cutoff_utc") is not None:
        raise ValueError("Expected the first scheduled replay request")
    validate_request(request, replay_run_id=schedule.run, cutoff_utc=schedule.first.isoformat())
    policy = load_targets()
    audit = load_quality_audit(client, os.environ["MODEL_BUCKET"], request)
    record = checked_pair(request, audit=audit, targets=policy)
    models = {}
    with TemporaryDirectory() as folder:
        for model in MODELS:
            prepared = _prepare(request, model, audit, policy, folder)
            verify_selection(record, model, prepared["selection"])
            models[model] = _review(client, prepared)
    checked_pair(request, audit=audit, targets=policy)
    return {"ready": all(v["status"] != "review_required" for v in models.values()), "models": models}
