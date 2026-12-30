"""Per-replay PVC adapter for the data team's month-end publisher."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from data06.export_retraining import child, decode, digest, identifier, install_files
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


def _collect(root, run, config):
    from data06.collect_retraining import collect

    paths = _collection_plan(root, run, config)
    before = [digest(p) for p in paths]
    target = child(root, f"input/{run}")
    # Keep staging and final links on the same run-specific volume mount.
    with TemporaryDirectory(dir=target) as tmp:
        stage = collect(paths[0], Path(tmp), run)
        if before != [digest(p) for p in paths]:
            raise ValueError("Collection inputs changed")
        files = {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob("*") if p.is_file()}
        marker = "collection.json"
        proof = files.pop(marker)
        committed = child(target, marker).exists()
        for name, sha in {**files, marker: proof}.items():
            path = child(target, name)
            if path.exists() and digest(path) != sha:
                raise FileExistsError("Conflicting collected inputs")
        install_files(stage, target, files, committed)
        install_files(stage, target, {marker: proof}, committed)


def _publish(root, run):
    work = child(root / "prepared", run)
    output = child(root / "exports", run)
    with TemporaryDirectory(dir=output) as tmp:
        stage = prepare(root / "input", child(work, ".work"), Path(tmp), run)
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
    if config:
        _collect(root, run, config)
    _publish(root, run)
    return True
