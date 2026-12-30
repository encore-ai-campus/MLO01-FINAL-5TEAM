"""Produce immutable incoming files for a scheduled replay. No reservation or training."""
from datetime import timedelta
import json
import os
from pathlib import Path
import re

from ml.conversion_model.evaluation.candidate_decision import REQUIRED_CANDIDATE_DAYS
from ml.conversion_model.storage import digest, read_json
from ml.retraining.cutoff_inputs import (
    MODELS, _check_paths, scoped_path, validate_publication, verified_file, verify_attempt,
)
from ml.retraining.steps import (
    conversion_window, delta_versions, recommendation_window, run_inputs, utc, validate_quality_audit,
)


def _split(plan):
    if set(plan) != {"run_id", "audit_attempt", "previous_cutoff_utc", *MODELS}:
        raise ValueError("Expected scheduled identity and both model plans")
    settings, sources = {}, {}
    for model in MODELS:
        part = dict(plan[model])
        forbidden = {"request", "binding", "quality_audit", "official_preparation", "frozen_input"}
        if forbidden.intersection(part):
            raise ValueError("Cannot supply derived worker fields")
        settings[model] = {key: part.pop(key) for key in ("current_version", "evaluation_period_utc", "code_version")
                           if key in part}
        sources[model] = part
    return settings, sources


def _snapshot(folder, hashes):
    from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES

    if set(hashes) != set(SNAPSHOT_FILES):
        raise ValueError("Incomplete snapshot export")
    for name in SNAPSHOT_FILES:
        verified_file({"path": str(scoped_path(folder) / name), "sha256": hashes[name]})
    return read_json(Path(folder) / "snapshot.json")


def _check_training(training, cutoff):
    start, end = map(utc, training["training_period_utc"])
    valid_start, valid_end = map(utc, training["validation_period_utc"])
    if not start < end <= valid_start < valid_end <= utc(cutoff):
        raise ValueError("Training or validation crosses the cutoff")


def _coverage(buy, meta, replay, cutoff, period):
    from ml.retraining.replay_sources import development, evaluation_matches
    context = dict(replay_run_id=replay, mode="demo", cutoff_utc=cutoff, snapshot_id=meta["snapshot_id"],
                   delta_versions=delta_versions(meta))
    if "replay_sources" in buy:
        context["replay_sources"] = buy["replay_sources"]
    _check_training(buy["training"], cutoff)
    if meta["source"] != "replay" or meta["replay_run_id"] != development(context):
        raise ValueError("Purchase snapshot belongs to another replay")
    start, end = conversion_window(cutoff, period)
    if end - start != timedelta(days=REQUIRED_CANDIDATE_DAYS):
        raise ValueError("Expected three days of purchase evaluation")
    if "evaluation_snapshot" not in buy:
        if utc(meta["complete_before_utc"]) < end:
            raise ValueError("Incomplete purchase evaluation coverage")
        return
    if utc(meta["complete_before_utc"]) != utc(cutoff):
        raise ValueError("Separate training snapshot must end at the cutoff")
    ref = buy["evaluation_snapshot"]
    other = _snapshot(ref["snapshot"], ref["export_sha256"])
    keys = ("source", "sample", "input_version", "label_version")
    if (other["snapshot_id"] != ref["snapshot_id"] or other["snapshot_id"] == meta["snapshot_id"]
            or any(other[k] != meta[k] for k in keys) or other["replay_run_id"] != replay
            or not evaluation_matches(context, other)
            or not utc(other["observation_start_utc"]) <= start < end <= utc(other["complete_before_utc"])):
        raise ValueError("Incompatible purchase evaluation snapshot")
    _require_refs(ref, ("quality_audit",))
    audit = read_json(verified_file(ref["quality_audit"]))
    validate_quality_audit(audit, replay, other["snapshot_id"])
    if delta_versions(audit) != delta_versions(other):
        raise ValueError("Evaluation audit differs from its snapshot")


def _require_refs(part, names):
    for name in names:
        ref = part.get(name)
        if not isinstance(ref, dict) or not {"path", "sha256"} <= ref.keys():
            raise ValueError(f"Expected a pinned input reference for {name}")


def _require_inputs(buy, rec):
    _require_refs(buy["worker_inputs"], ("samples", "team_labels", "confirmations"))
    _require_refs(rec, ("requests", "events", "sample_manifest"))
    if "evaluation_snapshot" in buy:
        _require_refs(buy["evaluation_snapshot"], ("team_labels", "confirmations"))
    if "snapshot" not in buy["worker_inputs"]:
        raise ValueError("Missing purchase inputs")
    if not {"interest_batches", "relations"} <= rec.keys():
        raise ValueError("Missing recommendation inputs")


def _request(replay, cutoff, plan, settings, sources):
    buy, rec = (sources[m] for m in MODELS)
    _require_inputs(buy, rec)
    meta = _snapshot(buy["worker_inputs"]["snapshot"], buy["export_sha256"])
    _coverage(buy, meta, replay, cutoff, settings["conversion_model"]["evaluation_period_utc"])
    request = dict(run_id=plan["run_id"], replay_run_id=replay, mode="demo", trigger="scheduled",
                   evaluation_mode="replay", cutoff_utc=cutoff, previous_cutoff_utc=plan["previous_cutoff_utc"],
                   sample_version=meta["sample"]["version"], snapshot_id=meta["snapshot_id"],
                   delta_versions=delta_versions(meta), audit_attempt=plan["audit_attempt"], models=settings)
    from ml.retraining.replay_sources import development, validate_source
    if "replay_sources" in buy:
        request["replay_sources"] = buy["replay_sources"]
    for model in MODELS:
        validate_source(request, sources[model], model)
    selection = rec["selection"]
    if (selection["replay_run_id"] != development(request)
            or any(selection[k] != request[k] for k in ("snapshot_id", "sample_version"))
            or delta_versions(selection) != request["delta_versions"]
            or selection["sample_user_list_sha256"] != meta["sample"]["user_list_sha256"]
            or rec["current_bundle"]["version"] != settings["rec_model"]["current_version"]):
        raise ValueError("Recommendation selection differs from the scheduled cutoff")
    return request


def _references(value, folder):
    if isinstance(value, list):
        for item in value:
            _references(item, folder)
    elif isinstance(value, dict):
        if "path" in value:
            if "sha256" not in value:
                raise ValueError("Missing input file SHA-256")
            verified_file({"path": str(folder / value["path"]), "sha256": value["sha256"]})
        for item in value.values():
            _references(item, folder)


def _validate(request, sources, audit, folder):
    from ml.retraining.steps import load_targets

    from ml.retraining.service_validation import ServiceValidation

    targets = load_targets()
    verify_attempt(request, audit)
    shared = {k: v for k, v in request.items() if k != "models"}
    for model, source in sources.items():
        ctx = run_inputs({**shared, **request["models"][model], "model": model}, audit, targets)
        validate_publication(model, source["publication"], ctx["current_version"])
        _check_paths(model, source, folder)
        _references(source, folder)
        if "service_validation" in source:
            ServiceValidation(source["service_validation"]).runtime(ctx)
        if model == "rec_model":
            recommendation_window(ctx, ctx["evaluation_period_utc"])
    buy = sources["conversion_model"]
    for role, parts in buy["baseline_models"].items():
        for kind, path in parts.items():
            verified_file({"path": path, "sha256": buy["baseline_sha256"][role][kind]})


def _unique(root, request):
    for path in root.glob("*/incoming/common-request.json"):
        if path.resolve() != path:
            raise ValueError("Redirected incoming request")
        prior = read_json(path)
        if (prior.get("replay_run_id") == request["replay_run_id"]
                and utc(prior["cutoff_utc"]) == utc(request["cutoff_utc"])
                and path.parent.parent.name != request["run_id"]):
            raise ValueError("Another run already supplies this replay cutoff")


def _publish(folder, request, sources):
    from ml.retraining.recommendation_worker import pin

    files = {"sources.json": sources, "common-request.json": request}
    expected = {k: _encoded(body) for k, body in files.items()}
    present = {k for k in files if (folder / k).exists()}
    if any((folder / k).resolve() != folder / k for k in files):
        raise ValueError("Redirected incoming file")
    if present:
        if present != set(files) or any((folder / k).read_bytes() != expected[k] for k in files):
            raise ValueError("Incomplete or conflicting incoming pair")
    else:
        if (folder.parent / "inputs").exists():
            raise ValueError("Keep existing prepared inputs")
        folder.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            pin(folder / name, body)
            if (folder / name).read_bytes() != expected[name]:
                raise ValueError("Concurrent incoming file differs")
    return {k: {"path": str(folder / k), "sha256": digest(folder / k)} for k in files}


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()


def _validated_pair(replay_run_id, cutoff_utc, plan, s3, bucket):
    """Materialize both producer inputs before prepare_due, using the original audit and supplied model plans."""
    from mlops.quality_publication import load_audit

    settings, sources = _split(plan)
    for value in (replay_run_id, plan["run_id"]):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("Invalid scheduled identifier")
    if replay_run_id == plan["run_id"] or type(plan["audit_attempt"]) is not int or plan["audit_attempt"] < 1:
        raise ValueError("Expected distinct replay and training IDs and a positive audit attempt")
    root = scoped_path(os.environ["ML_RETRAINING_OUTPUT_ROOT"]).resolve()
    folder = root / plan["run_id"] / "incoming"
    if root == root.parent or folder.resolve() != folder:
        raise ValueError("Redirected run directory")
    try:
        request = _request(replay_run_id, cutoff_utc, plan, settings, sources)
        _unique(root, request)
        audit = load_audit(s3, bucket, request)
        _validate(request, sources, audit, folder.parent / "inputs")
    except (KeyError, TypeError) as exc:
        raise ValueError("Missing or invalid scheduled input metadata") from exc
    return folder, request, sources


def generate_incoming(replay_run_id, cutoff_utc, plan, s3, bucket):
    """Low-level generator for supplied periods. Use generate_demo_incoming for the monthly demo."""
    return _publish(*_validated_pair(replay_run_id, cutoff_utc, plan, s3, bucket))
