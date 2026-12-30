"""Per-replay PVC adapter for the data team's month-end publisher."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from data06.export_retraining import child, decode, digest, identifier, install_files, read_audit
from data06.prepare_retraining import MONTH_END, prepare, require_month_end
from ml.retraining.scheduled_replay import _closed
from ml.retraining.steps import utc


def _commit(stage, target):
    # prepare() normally creates temporary siblings. Our parent directories are
    # read-only, so finish its private transaction within this run's mount.
    manifest = child(stage, "data.json")
    marker = child(stage, "data.json.sha256")
    if marker.read_text(encoding="ascii").strip() != digest(manifest):
        raise ValueError("Invalid staged inventory")
    inventory = decode(manifest.read_bytes())
    if inventory["replay_run_id"] != target.name:
        raise ValueError("Wrong staged replay")
    ready = child(target, marker.name)
    committed = ready.exists()
    if committed and ready.read_bytes() != marker.read_bytes():
        raise FileExistsError("Different published inventory")
    install_files(stage, target, inventory["verified_hashes"], committed)
    for path in (manifest, marker):
        install_files(stage, target, {path.name: digest(path)}, committed)


def _collection_plan(root, run, config):
    plan = child(root, f"plans/{identifier(run)}.json")
    if str(plan) != config or not plan.is_file():
        raise ValueError("Missing run-specific collection plan")
    data = decode(plan.read_bytes())
    if data["replay_run_id"] != run or data["start"] != "2019-11-01T00:00:00Z":
        raise ValueError("Incomplete or different replay")
    paths = [plan]
    for key, name in (("responses", "responses.jsonl"), ("summary", "summary.json")):
        source = child(root, f"requests/{run}/{name}")
        if data[key] != str(source) or not source.is_file() or not source.stat().st_size:
            raise ValueError("Missing run-specific generator output")
        paths.append(source)
    return paths


def _install_collection(stage, target, marker):
    files = {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob("*") if p.is_file()}
    proof = files.pop(marker)
    committed = child(target, marker).exists()
    for name, sha in {**files, marker: proof}.items():
        path = child(target, name)
        if path.exists() and digest(path) != sha:
            raise FileExistsError("Conflicting collected inputs")
    install_files(stage, target, files, committed)
    install_files(stage, target, {marker: proof}, committed)


def _live_plan(root, run, settings, fetch):
    from data06.collect_retraining import START
    from data06.prepare_retraining import SHORT_START, TRAINING_RUN
    from data06.retraining_boundary import auto_plan

    source = os.environ.get("TRAINING_SOURCE", "")
    start = SHORT_START if source else START
    expected = dict(replay_run_id=run, start=start, auto_plan=True)
    if run == TRAINING_RUN or settings != expected or settings["auto_plan"] is not True:
        raise ValueError("Unexpected automatic collection settings")
    if source and source != str(child(root, f"input/{TRAINING_RUN}")):
        raise ValueError("Unexpected training source")
    log = child(root, f"requests/{run}/responses.jsonl")
    if not log.is_file() or not log.stat().st_size:
        raise ValueError("Missing live generator output")
    plan = auto_plan(root, run, os.environ, fetch)
    if plan["start"] != start:
        raise ValueError("Inconsistent replay start")
    plan["responses"] = str(log)
    return plan


def _stage(root, run, config, folder, fetch):
    from data06.collect_retraining import collect, line

    path = child(root, f"plans/{identifier(run)}.json")
    if config != str(path) or not path.is_file():
        raise ValueError("Missing run-specific collection plan")
    settings = decode(path.read_bytes())
    if "auto_plan" in settings:
        paths = [path]
        pinned = folder / "auto-plan.json"
        plan = _live_plan(root, run, settings, fetch)
        pinned.write_bytes(line(plan).encode())
    else:
        if os.environ.get("TRAINING_SOURCE") or "training_source" in settings:
            raise ValueError("Split replay requires auto-plan")
        paths = _collection_plan(root, run, config)
        pinned = path
    before = [digest(p) for p in paths]
    stage = collect(pinned, folder, run) if fetch is read_audit else collect(pinned, folder, run, fetch)
    if before != [digest(p) for p in paths] or decode(path.read_bytes()) != settings:
        raise ValueError("Collection inputs changed")
    return stage


def _collect(root, run, config, fetch=read_audit):
    target = child(root, f"input/{identifier(run)}")
    with TemporaryDirectory(dir=target) as tmp:
        stage = _stage(root, run, config, Path(tmp), fetch)
        _install_collection(stage, target, "collection.json")


def _publish(root, run, fetch=read_audit):
    work = child(root / "prepared", run)
    output = child(root / "exports", run)
    with TemporaryDirectory(dir=output) as tmp:
        args = root / "input", child(work, ".work"), Path(tmp), run
        stage = prepare(*args) if fetch is read_audit else prepare(*args, fetch=fetch)
        frozen = child(work / ".work", run)
        install_files(frozen, work, {"sources.json": digest(frozen / "sources.json")}, False)
        _commit(stage, output)


def publish_month(client, run):
    """Do not attempt the write until the same run has both boundary records."""
    root = Path("/opt/airflow/shared/retraining")
    expected = root / "exports" / identifier(run)
    if (os.environ.get("ML_REPLAY_AUTO_EXPORT") != "1"
            or os.environ.get("ML_REPLAY_CATALOG_ROOT") != str(expected)
            or os.environ.get("ML_REQUIRE_CUTOFF_MANIFESTS") != "1"
            or os.environ.get("ML_RETRAINING_OUTPUT_ROOT", str(root)) != str(root)):
        raise ValueError("Inconsistent monthly export configuration")
    if not _closed(client, run, utc(MONTH_END)):
        return False
    require_month_end(client, run)
    config = os.environ.get("ML_REPLAY_COLLECT_CONFIG", "")
    if config != os.environ.get("ML_EXPECTED_COLLECT_CONFIG", config):
        raise ValueError("Scheduler and worker collection plans differ")
    source = os.environ.get("TRAINING_SOURCE", "")
    if source != os.environ.get("ML_EXPECTED_TRAINING_SOURCE", "") or (source and not config):
        raise ValueError("Scheduler and worker training sources differ")
    if config:
        _collect(root, run, config)
    _publish(root, run)
    return True
