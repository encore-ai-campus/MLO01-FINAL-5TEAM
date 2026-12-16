"""Prepare the oldest due cutoff and reserve one immutable Airflow run for it."""

import hashlib
import json
import logging
import os
from pathlib import Path
import re

from ml.retraining.steps import utc
from reco.replay_resume import canonical, unique_object

TRAINING_DAG = "common_model_retraining"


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


def _pending(client, schedule):
    clock = schedule.clock(client)
    if not clock or clock["status"] != "replaying":
        return
    now = utc(clock["replay_time_utc"])
    key = f"rec:replay:training:{schedule.run}"
    records = client.hgetall(key)
    due = schedule.first
    while due <= now:
        cutoff = due.isoformat().replace("+00:00", "Z")
        reservation = json.loads(records.get(cutoff, "{}"))
        if not reservation.get("confirmed"):
            yield key, cutoff, reservation
        due += schedule.interval


def _training_active(ti):
    return ti.get_dr_count(dag_id=TRAINING_DAG, states=["queued", "running"]) > 0


def due_now(client, schedule, ti=None):
    if next(_pending(client, schedule), None) is None:
        return False
    # Avoid scheduling a full ML pod every minute while the previous training run is active.
    return ti is None or not _training_active(ti)


def next_training(client, schedule, ti, s3):
    """Only advance a reservation after Airflow has observed that exact run."""
    if _training_active(ti):
        logging.info("Training still active. Keep the pending cutoff.")
        return None
    for key, cutoff, reservation in _pending(client, schedule):
        if not reservation:
            break
        run_id = reservation["run_id"]
        if not ti.get_dr_count(dag_id=TRAINING_DAG, run_ids=[run_id]):
            break  # A lost trigger can be sent again only with the same ID and digest.
        state = ti.get_dagrun_state(TRAINING_DAG, run_id)
        logging.info("replay=%s cutoff=%s run_id=%s state=%s", schedule.run, cutoff, run_id, state)
        if state != "success":
            if state == "failed":
                raise RuntimeError(f"Recover the original failed training run {run_id}")
            return None
        client.hset(key, cutoff, canonical({**reservation, "confirmed": True}))
    else:
        return None

    logging.info("Preparing replay=%s cutoff=%s", schedule.run, cutoff)
    if os.environ.get("ML_REQUIRE_CUTOFF_MANIFESTS") != "1":
        raise ValueError("Enable ML_REQUIRE_CUTOFF_MANIFESTS=1 on the training workers")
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
