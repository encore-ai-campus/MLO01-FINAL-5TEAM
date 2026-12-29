"""Prepare the oldest due cutoff and reserve one immutable Airflow run for it."""

import hashlib
import json
import logging
import os
from pathlib import Path
import re

from ml.retraining.steps import utc
from reco.replay_resume import canonical, unique_object

# Re-export the scheduling helpers used by replay checks.
from mlops.replay_clock import TRAINING_DAG, _pending, _training_active, due_now


def _read(path):
    if path.resolve() != path:
        raise ValueError("Redirected ML input")
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique_object)


def prepare_due(run, cutoff, s3):
    """ML owns run_id. Locate its folder by the replay identity, never by mtime."""
    from ml.retraining.cutoff_inputs import prepare_cutoff_request

    root = Path(os.environ["ML_RETRAINING_OUTPUT_ROOT"])
    if not root.is_absolute() or root == root.parent:
        raise ValueError("Expected an absolute ML output directory")
    root = root.resolve(strict=True)
    matches = []
    for path in root.glob("*/incoming/common-request.json"):
        spec = _read(path)
        if spec.get("replay_run_id") != run or utc(spec["cutoff_utc"]) != utc(cutoff):
            continue
        _validate_identity(spec, run, cutoff)
        if path.parent.parent.name != spec["run_id"]:
            raise ValueError("Expected the ML run_id to match its directory")
        matches.append((spec, path.parent))
    if not matches:
        raise FileNotFoundError(f"No incoming/common-request.json for {run} at {cutoff}")
    if len(matches) != 1:
        raise ValueError(f"Multiple incoming requests for {run} at {cutoff}")
    spec, incoming = matches[0]
    sources = _read(incoming / "sources.json")
    prepared = prepare_cutoff_request(spec, sources, s3, os.environ["MODEL_BUCKET"])
    return validate_request(prepared, replay_run_id=run, cutoff_utc=cutoff)


def _validate_identity(request, replay_run_id, cutoff_utc):
    if (not isinstance(request, dict) or request.get("mode") != "demo"
            or request.get("evaluation_mode", "replay") != "replay"
            or request.get("trigger", "scheduled") != "scheduled"
            or request.get("replay_run_id") != replay_run_id
            or request.get("run_id") == replay_run_id
            or not isinstance(request.get("cutoff_utc"), str)
            or utc(request["cutoff_utc"]) != utc(cutoff_utc)):
        raise ValueError("Expected the scheduled demo request for this replay and cutoff")
    for key in ("replay_run_id", "run_id"):
        value = request.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(f"Invalid {key}")


def validate_request(request: dict, *, replay_run_id: str, cutoff_utc: str) -> dict:
    """Require the supplied replay and both verified manifests. Never use fixed inputs."""
    _validate_identity(request, replay_run_id, cutoff_utc)
    models = {"conversion_model", "rec_model"}
    for key in ("models", "input_manifests"):
        if not isinstance(request.get(key), dict) or set(request[key]) != models:
            raise ValueError(f"Both replay models are required in {key}")
    for settings in request["models"].values():
        if (not isinstance(settings, dict)
                or set(settings) - {"current_version", "evaluation_period_utc", "code_version"}):
            raise ValueError("Model settings cannot override the shared request")
    if request.get("input_mode") != "cutoff_manifests" or not request.get("input_check"):
        raise ValueError("Expected the paired cutoff input check")

    # Only the ML worker image needs the per-cutoff validator and its dependencies.
    # It verifies the two files, their bindings, the check hashes and both pass records.
    from ml.retraining.cutoff_inputs import checked_pair
    from ml.retraining.steps import load_targets

    checked_pair(request, targets=load_targets())
    return request


def _demo_plan(replay_run_id, cutoff_utc, live):
    """Open the pinned handoff only when ML has verified the daily boundary and resume."""
    from ml.retraining.cutoff_inputs import artifact_path
    from ml.retraining.replay_materials import ReplayMaterials

    ref = {"path": os.environ["ML_REPLAY_MATERIALS_PATH"], "sha256": os.environ["ML_REPLAY_MATERIALS_SHA256"]}
    path = artifact_path(ref)
    if path.resolve() != path or not path.is_file():
        raise ValueError("Missing or redirected replay materials manifest")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("Replay materials manifest changed")
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != {"export_root", "verified_hashes", "settings"}:
        raise ValueError("Invalid replay materials manifest")
    plan_for = ReplayMaterials(data["export_root"], data["verified_hashes"], data["settings"])
    return plan_for(replay_run_id, cutoff_utc, live)


def _incoming_ready(client, schedule, cutoff, s3):
    path = os.environ.get("ML_REPLAY_MATERIALS_PATH")
    checksum = os.environ.get("ML_REPLAY_MATERIALS_SHA256")
    if path is None and checksum is None:
        return True  # Regular schedules use the existing prepared incoming pair.
    if not path or not checksum:
        raise ValueError("Set both ML_REPLAY_MATERIALS_PATH and ML_REPLAY_MATERIALS_SHA256")
    from ml.retraining.scheduled_replay import generate_demo_incoming

    return generate_demo_incoming(client, schedule, cutoff, s3, _demo_plan) is not None


def _next_due(client, schedule, ti):
    """Only advance a reservation after Airflow has observed that exact run."""
    for key, cutoff, reservation in _pending(client, schedule):
        if not reservation:
            return key, cutoff, reservation
        run_id = reservation["run_id"]
        if not ti.get_dr_count(dag_id=TRAINING_DAG, run_ids=[run_id]):
            return key, cutoff, reservation  # Lost trigger. Recheck the original ID and digest.
        state = ti.get_dagrun_state(TRAINING_DAG, run_id)
        logging.info("replay=%s cutoff=%s run_id=%s state=%s", schedule.run, cutoff, run_id, state)
        if state != "success":
            if state == "failed":
                raise RuntimeError(f"Recover the original failed training run {run_id}")
            return None
        client.hset(key, cutoff, canonical({**reservation, "confirmed": True}))
    return None


def next_training(client, schedule, ti, s3):
    """Generate inputs for new demo cutoffs only. Never regenerate a reserved request."""
    if _training_active(ti):
        logging.info("Training still active. Keep the pending cutoff.")
        return None
    due = _next_due(client, schedule, ti)
    if due is None:
        return None

    key, cutoff, reservation = due
    logging.info("Preparing replay=%s cutoff=%s", schedule.run, cutoff)
    if os.environ.get("ML_REQUIRE_CUTOFF_MANIFESTS") != "1":
        raise ValueError("Enable ML_REQUIRE_CUTOFF_MANIFESTS=1 on the training workers")
    if not reservation and not _incoming_ready(client, schedule, cutoff, s3):
        return None
    spec = prepare_due(schedule.run, cutoff, s3)
    run_id = spec["run_id"]
    body = canonical({"run_id": run_id, "sha256": hashlib.sha256(canonical(spec).encode()).hexdigest()})
    current = schedule.clock(client)
    if (not current or current["status"] != "replaying" or utc(current["replay_time_utc"]) < utc(cutoff)
            or _training_active(ti)):
        return None
    if ti.get_dr_count(dag_id=TRAINING_DAG, run_ids=[run_id]):
        raise ValueError(f"Airflow run_id already used: {run_id}")
    if not client.hsetnx(key, cutoff, body) and client.hget(key, cutoff) != body:
        raise ValueError("Another ML run or input already owns this replay cutoff")
    logging.info("Triggering run_id=%s replay=%s cutoff=%s manifests=%s check=%s",
                 run_id, schedule.run, cutoff, spec["input_manifests"], spec["input_check"])
    return spec
