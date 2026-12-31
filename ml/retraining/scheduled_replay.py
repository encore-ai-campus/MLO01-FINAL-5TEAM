"""Opt-in monthly demo gate. The shared scheduler still owns selection, locking and submission."""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import json
import os
import re

from ml.retraining.cutoff_inputs import MODELS
from ml.retraining.scheduled_inputs import _validated_pair, _publish
from ml.retraining.steps import monthly_recommendation_period, utc
from reco.replay_resume import boundary_context, canonical, unique_object, validate_signal

_STEP = timedelta(hours=6)


def _stamp(time):
    return time.isoformat().replace("+00:00", "Z")


def windows(cutoff_utc):
    cutoff = utc(cutoff_utc)
    start = cutoff + _STEP
    period = monthly_recommendation_period(cutoff) or (start, start + _STEP)
    return {"conversion_model": [_stamp(start), _stamp(start + timedelta(days=3))],
            "rec_model": [_stamp(t) for t in period]}


def _closed(client, run, boundary):
    entries = client.hgetall(f"rec:replay:daily_results:{run}")
    found = []
    for field, value in entries.items():
        item = json.loads(value, object_pairs_hook=unique_object)
        signal = item["signal"]
        if utc(signal["boundary_time_utc"]) == boundary:
            found.append((field, signal, item["result"]))
    if not found:
        return False
    if len(found) != 1:
        raise ValueError("Ambiguous day-close result")
    field, signal, result = found[0]
    context = boundary_context(run, signal["boundary_time_utc"], signal["behavior_topic"], signal["behavior_end_offsets"])
    validate_signal(signal, context)
    expected = {"day": (boundary - timedelta(days=1)).date().isoformat(), "quality": "pass",
                "interest": "success", "fallback": "success"}
    if (field != context["boundary_id"] or any(result.get(k) != v for k, v in expected.items())
            or not re.fullmatch("[0-9a-f]{64}", result["completion_sha256"]) or not result["quality_key"]):
        raise ValueError("Invalid daily completion evidence")
    return _resumed(client, signal)


def _resumed(client, signal):
    raw = client.hget(f"rec:replay:resume_ack:{signal['replay_run_id']}", signal["boundary_id"])
    if not raw:
        return False
    ack = json.loads(raw, object_pairs_hook=unique_object)
    keys = ("request_id", "boundary_id", "replay_run_id", "boundary_time_utc", "behavior_topic", "behavior_end_offsets")
    if (ack["signal_sha256"] != sha256(canonical(signal).encode()).hexdigest()
            or type(ack["logical_resume_count"]) is not int or ack["logical_resume_count"] != 1
            or any(ack[k] != signal[k] for k in keys) or ack["state"] not in ("accepted", "resumed")):
        raise ValueError("Inconsistent replay resume acknowledgement")
    return ack["state"] == "resumed"


def _confirmed(records, cutoffs):
    prior = set()
    for cutoff in cutoffs:
        if cutoff not in records:
            return False
        record = json.loads(records[cutoff], object_pairs_hook=unique_object)
        if record.get("confirmed") is not True:
            return False
        if (not re.fullmatch("[0-9a-f]{64}", record["sha256"])
                or not re.fullmatch("[A-Za-z0-9_-]+", record["run_id"]) or record["run_id"] in prior):
            raise ValueError("Invalid prior reservation")
        prior.add(record["run_id"])
    return True


def due_cutoff(client, schedule, cutoff_utc):
    """Wait for the daily result, resume acknowledgement and the prior DAG's successful reservation."""
    first = schedule.first
    if schedule.interval != _STEP or first != utc("2019-11-27T00:00:00Z"):
        raise ValueError("Unexpected demo schedule")
    times = [_stamp(first + i * _STEP) for i in range(3)]
    if cutoff_utc not in times:
        return False
    clock = schedule.clock(client)
    boundary = first + timedelta(days=4)
    if (not clock or clock["replay_run_id"] != schedule.run or clock["status"] != "replaying"
            or utc(clock["replay_time_utc"]) < boundary or not _closed(client, schedule.run, boundary)):
        return False
    records = client.hgetall(f"rec:replay:training:{schedule.run}")
    index = times.index(cutoff_utc)
    return not any(t in records for t in times[index:]) and _confirmed(records, times[:index])


def _pointer(s3, model):
    from ml.trial_registry import object_bytes

    bucket = os.environ["MODEL_BUCKET"]
    key = f"{os.environ['MODEL_PREFIX'].strip('/')}/{model}/current.json"
    raw, _ = object_bytes(s3, bucket, key)
    pointer = json.loads(raw, object_pairs_hook=unique_object)
    payload, _ = object_bytes(s3, bucket, pointer["bundle_key"])
    if sha256(payload).hexdigest() != pointer["bundle_sha256"]:
        raise ValueError("Changed service bundle")
    return pointer, json.loads(payload, object_pairs_hook=unique_object)


def read_live(s3, model):
    """Use the configured service origin and token only. The input cannot supply an endpoint."""
    from ml.retraining.service_validation import api_metadata

    pointer, bundle = _pointer(s3, model)
    current = api_metadata({
        "model_info_url": os.environ["MODEL_VERSION_API"].rstrip("/") + "/internal/model-version/" + model,
        "token_file": os.environ.get("MODEL_VERSION_TOKEN_FILE", "/run/secrets/recommendation_token"),
    })
    version = pointer[model + "_version"]
    if (not isinstance(version, str) or not version or current[model + "_version"] != version
            or current.get("is_fallback") is True or current["bundle_sha256"] != pointer["bundle_sha256"]):
        raise ValueError("Model API and published version differ")
    live = {"version": version, "bundle_sha256": current["bundle_sha256"], "bundle_key": pointer["bundle_key"]}
    if model == "conversion_model":
        model_hash = sha256(bundle["model_json"].encode()).hexdigest()
        if current.get("model_sha256", model_hash) != model_hash:
            raise ValueError("Purchase API and published model differ")
        live.update(model_sha256=model_hash, calibration=bundle.get("calibration"))
    else:
        # The version endpoint may only return the version and immutable bundle digest.
        retriever = current.get("retriever_version", bundle["settings"]["retriever_version"])
        if (not retriever or pointer["settings"] != bundle["settings"] or bundle["settings"]["retriever_version"] != retriever
                or bundle["relation"]["retriever_version"] != retriever):
            raise ValueError("Recommendation relation differs from published settings")
        live.update(retriever_version=retriever, ranker_sha256=bundle["checksums"]["ranker.txt"])
    return live


def bind_plan(materials, cutoff, previous, live):
    """Fill only missing derived fields. Reject stale versions or caller-supplied window overrides."""
    plan = deepcopy(materials)
    if plan.setdefault("previous_cutoff_utc", previous) != previous:
        raise ValueError("Wrong previous cutoff")
    for model, period in windows(cutoff).items():
        part = plan[model]
        version = live[model]["version"]
        if part.setdefault("current_version", version) != version:
            raise ValueError("Stale baseline version")
        if part.setdefault("evaluation_period_utc", period) != period:
            raise ValueError("Wrong demo evaluation period")
    if "evaluation_snapshot" not in plan["conversion_model"]:
        raise ValueError("Separate training and monthly evaluation exports required")
    return plan


def _baseline(sources, live):
    from ml.conversion_model.storage import read_json

    buy = sources["conversion_model"]
    current = live["conversion_model"]
    calibration = buy["baseline_models"]["current"].get("calibration")
    if (buy["baseline_sha256"]["current"]["model"] != current["model_sha256"]
            or (read_json(Path(calibration)) if calibration else None) != current["calibration"]):
        raise ValueError("Purchase baseline differs from active bundle")
    rec = sources["rec_model"]
    current = live["rec_model"]
    bundle = rec["current_bundle"]
    if (bundle["retriever_version"] != current["retriever_version"]
            or bundle["retriever_version"] not in rec["relations"]
            or bundle["ranker"]["sha256"] != current["ranker_sha256"]):
        raise ValueError("Stale recommendation ranker or relation")


def generate_demo_incoming(client, schedule, cutoff_utc, s3, plan_for):
    """Return None for no new request. The caller supplies verified raw materials for this exact cutoff."""
    if not due_cutoff(client, schedule, cutoff_utc):
        return None
    live = {model: read_live(s3, model) for model in MODELS}
    materials = plan_for(schedule.run, cutoff_utc, deepcopy(live))
    if materials is None:
        return None
    previous = None if utc(cutoff_utc) == schedule.first else _stamp(utc(cutoff_utc) - _STEP)
    plan = bind_plan(materials, cutoff_utc, previous, live)
    claims = _first_claims(plan, schedule.run, cutoff_utc)
    folder, request, sources = _validated_pair(schedule.run, cutoff_utc, plan, s3, os.environ["MODEL_BUCKET"])
    _verify_services(request, sources, live)
    if not _still_current(client, schedule, cutoff_utc, s3, live):
        return None
    published = _publish(folder, request, sources)
    if claims is not None:
        from ml.retraining.replay_review import first_cutoff_ready
        if not first_cutoff_ready(request, s3, schedule, claims):
            raise ValueError("Missing first-cutoff selection receipts")
        if not _still_current(client, schedule, cutoff_utc, s3, live):
            return None
    return published


def _still_current(client, schedule, cutoff_utc, s3, live):
    if not due_cutoff(client, schedule, cutoff_utc):
        return False
    if live != {model: read_live(s3, model) for model in MODELS}:
        raise ValueError("Active model changed while preparing the cutoff")
    return True


def _verify_services(request, sources, live):
    from ml.retraining.service_validation import ServiceValidation

    _baseline(sources, live)
    for model in MODELS:
        service = ServiceValidation(sources[model]["service_validation"])
        context = {**request, "model": model, "current_version": live[model]["version"]}
        if service.runtime(context).get("bundle_sha256") != live[model]["bundle_sha256"]:
            raise ValueError("Stale service verification bundle")
        if model == "rec_model":
            service.recommendation_request(context)


def _first_claims(plan, replay, cutoff):
    if "first_cutoff_claims" not in plan:
        if plan["previous_cutoff_utc"] is None and "replay_sources" in plan["conversion_model"]:
            raise ValueError("Missing first-cutoff preapproval policy for split replay")
        return None
    from ml.retraining.replay_review import validate_claim_pins

    if plan["previous_cutoff_utc"] is not None:
        raise ValueError("Legacy claim pins are only valid for the first cutoff")
    pins = plan.pop("first_cutoff_claims")
    validate_claim_pins(pins, plan["run_id"], replay, cutoff)
    return pins
