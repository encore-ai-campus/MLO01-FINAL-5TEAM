"""Separate independent preapproval from exact worker selection records."""
from hashlib import sha256
import json
import os
import re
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


def validate_claim_pins(pins, run_id, replay, cutoff):
    """The pinned policy describes an expected authorization, never a grant."""
    fields = {"run_id", "replay_run_id", "cutoff_utc", "sha256"}
    if (not isinstance(pins, dict) or set(pins) != fields or pins["run_id"] != run_id
            or pins["replay_run_id"] != replay or pins["cutoff_utc"] != cutoff
            or not isinstance(pins["sha256"], dict) or set(pins["sha256"]) != set(MODELS)):
        raise ValueError("Invalid first-cutoff claim pins")
    for value in pins["sha256"].values():
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError("Expected original claim SHA-256")


def _identity(pins):
    from ml.retraining.steps import utc

    if not isinstance(pins, dict):
        raise ValueError("Expected first-cutoff identity")
    replay, run = pins.get("replay_run_id"), pins.get("run_id")
    for value in (replay, run):
        if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_-]+", value):
            raise ValueError("Invalid replay or training ID")
    if replay == run or not isinstance(pins.get("cutoff_utc"), str):
        raise ValueError("Expected distinct IDs and an explicit UTC cutoff")
    cutoff = utc(pins["cutoff_utc"]).isoformat()
    validate_claim_pins(pins, run, replay, cutoff.replace("+00:00", "Z"))
    return replay, run, cutoff


def _original(client, location, identity, model, expected):
    from reco.replay_resume import unique_object

    bucket, prefix = location
    replay, run, cutoff = identity
    base = f"{prefix}/{model}/training-cutoffs"
    key = f"{base}/{cutoff}.json"
    raw = _optional(client, bucket, key)
    if raw is None or sha256(raw).hexdigest() != expected:
        raise ValueError("Missing or changed original training claim")
    claim = json.loads(raw, object_pairs_hook=unique_object)
    if (not isinstance(claim, dict) or set(claim) != {"request", "selection"}
            or not all(isinstance(v, dict) and "replay_run_id" not in v for v in claim.values())):
        raise ValueError("Expected an original legacy claim")
    old = claim["request"]
    if (old.get("model") != model or old.get("cutoff_utc") != cutoff
            or not isinstance(old.get("run_id"), str) or old["run_id"] in ("", run)):
        raise ValueError("Wrong original training claim")
    if _optional(client, bucket, f"{base}/replays/{replay}/{cutoff}.json") is not None:
        raise ValueError("Existing replay claim: inspect the original run")
    return {"legacy_key": key, "legacy_sha256": expected}


def preapproval_plan(pins, client):
    """Preview both immutable originals without requiring any future evaluation rows."""
    identity = _identity(pins)
    replay, run, cutoff = identity
    bucket, prefix = os.environ["MODEL_BUCKET"], os.environ["MODEL_PREFIX"].strip("/")
    if not bucket.strip() or not prefix:
        raise ValueError("Missing model storage location")
    models = {m: _original(client, (bucket, prefix), identity, m, pins["sha256"][m]) for m in MODELS}
    grant = dict(format="legacy-replay-pair-v1", replay_run_id=replay, run_id=run,
                 cutoff_utc=cutoff, models=models)
    plan = dict(bucket=bucket, key=f"{prefix}/legacy-replay-preapprovals/{replay}/{cutoff}.json",
                approval=grant)
    return dict(plan, review_sha256=sha256(encode(plan)).hexdigest())


def _approved(pins, client):
    plan = preapproval_plan(pins, client)
    if _optional(client, plan["bucket"], plan["key"]) != encode(plan["approval"]):
        raise ValueError("Missing or different independent first-cutoff preapproval")
    return plan


def publish_preapproval(pins, client, reviewed_sha256):
    """Offline operator action only. Not called from the replay or training path."""
    from ml.trial_registry import put_once

    plan = preapproval_plan(pins, client)
    if plan["review_sha256"] != reviewed_sha256:
        raise ValueError("First-cutoff preapproval preview changed")
    put_once(client, plan["bucket"], plan["key"], encode(plan["approval"]))
    if _approved(pins, client) != plan:
        raise ValueError("Preapproval changed during publication")
    return plan


def _checked_request(common, client, schedule):
    from ml.retraining.cutoff_inputs import ENVELOPE, scoped_path
    from mlops.replay_training import prepare_due

    folder = scoped_path(os.environ["ML_RETRAINING_OUTPUT_ROOT"]) / common["run_id"] / "inputs"
    # Recheck the immutable source pair on retries, even when request.json exists.
    prepared = prepare_due(schedule.run, common["cutoff_utc"], client)
    if encode({k: v for k, v in prepared.items() if k not in ENVELOPE}) != encode(common):
        raise ValueError("First-cutoff request changed during review")
    refs = {**prepared["input_manifests"], "check": prepared["input_check"]}
    if any(ref["path"] != str(folder / (key + ".json")) for key, ref in refs.items()):
        raise ValueError("Unexpected first-cutoff evidence path")
    return prepared


def _selection_receipts(request, client, schedule, grant):
    """Validate both worker selections before writing either exact compatibility record."""
    result = review_first_cutoff(request, client, schedule)
    plans = []
    for model in MODELS:
        part = result["models"][model]
        if part["status"] not in {"review_required", "approved"}:
            raise ValueError("Missing pinned legacy claim")
        plan = part["plan"]
        link = plan["approval"]
        if (plan["bucket"] != grant["bucket"] or link["model"] != model
                or any(link[k] != grant["approval"][k] for k in ("run_id", "replay_run_id"))
                or any(link[k] != v for k, v in grant["approval"]["models"][model].items())):
            raise ValueError("Worker selection differs from preapproved identity")
        plans.append(plan)
    return plans


def first_cutoff_ready(common, client, schedule, pins):
    """Bind the validated pair before reservation. No operator action during replay."""
    from ml.retraining.steps import utc
    from ml.trial_registry import put_once

    validate_claim_pins(pins, common["run_id"], schedule.run, common["cutoff_utc"])
    if (common["replay_run_id"] != schedule.run or utc(common["cutoff_utc"]) != schedule.first
            or common.get("previous_cutoff_utc") is not None):
        raise ValueError("Unexpected first-cutoff identity")
    grant = _approved(pins, client)
    request = _checked_request(common, client, schedule)
    plans = _selection_receipts(request, client, schedule, grant)
    if _approved(pins, client) != grant:
        raise ValueError("Preapproval changed before recording selections")
    for plan in plans:
        put_once(client, plan["bucket"], plan["key"], encode(plan["approval"]))
    for plan in plans:
        if _optional(client, plan["bucket"], plan["key"]) != encode(plan["approval"]):
            raise ValueError("Changed worker selection record")
    if _approved(pins, client) != grant:
        raise ValueError("Preapproval changed during selection binding")
    return True
