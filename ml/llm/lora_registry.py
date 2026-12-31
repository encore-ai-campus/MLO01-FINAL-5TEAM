"""Candidate-only MLflow transport. A registration never changes serving aliases."""
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import adapter_gate as gate
from .adapter_cycle import _encode, verify_readback
from .generation import _parse
from .model_snapshot import verify_adapter, verify_base

_PARTS = ("base", "adapter", "prompt", "generation")
_FILES = ("adapter_config.json", "adapter_model.safetensors")


def check_parts(folder, bundle):
    expected = {name + ".json" for name in _PARTS} | {"bundle.json", "adapter"}
    if {path.name for path in folder.iterdir()} != expected:
        raise ValueError("Unexpected candidate directory")
    paths = list(folder.rglob("*"))
    if any(p.is_symlink() for p in paths) or {p.name for p in (folder / "adapter").iterdir()} != set(_FILES):
        raise ValueError("Unlisted file or symbolic link")
    if _parse((folder / "bundle.json").read_bytes().decode()) != bundle:
        raise ValueError("Different bundle")
    for name in _PARTS:
        data = (folder / (name + ".json")).read_bytes()
        if sha256(data).hexdigest() != bundle[name + "_sha256"]:
            raise ValueError("Changed bundle component")
    verify_adapter(folder / "adapter", (folder / "adapter.json").read_bytes(), bundle["adapter_sha256"])


def _record(bundle, version):
    digest = gate._sha(json.dumps(bundle, sort_keys=True, separators=(",", ":")))
    return dict(version=str(version), bundle_sha256=digest, scope="situation")


def register(client, experiment_id, name, folder, result):
    """Explicit call with a configured MlflowClient and existing model, after local comparison."""
    bundle = result["bundle"]
    report = result["report"]
    check_parts(folder, bundle)
    record = _record(bundle, "pending")
    verify_readback(bundle, record, record)
    if record["bundle_sha256"] != report["candidate_bundle_sha256"]:
        raise ValueError("Candidate mismatch")
    if gate._sha(_encode(result["run"])) != report["run_sha256"]:
        raise ValueError("Changed comparison")
    client.get_registered_model(name)
    tags = dict(bundle_sha256=record["bundle_sha256"], scope="situation", decision=report["decision"],
                run_sha256=report["run_sha256"], training_sha256=result["training_sha256"])
    run = client.create_run(experiment_id, tags=tags)
    rid = run.info.run_id
    try:
        client.log_artifacts(rid, str(folder), artifact_path="bundle")
        client.log_dict(rid, report, "report.json")
        source = run.info.artifact_uri.rstrip("/") + "/bundle"
        version = client.create_model_version(name=name, source=source, run_id=rid, tags=tags)
        if str(version.status) != "READY":
            raise RuntimeError("Candidate not ready")
    except Exception:
        client.set_terminated(rid, status="FAILED")
        raise
    client.set_terminated(rid, status="FINISHED")
    return _record(bundle, version.version)


def read_worker(client, name, registration, bundle, checkpoint):
    """Check on a worker with a pre-provisioned immutable base. Does not load or switch."""
    row = client.get_model_version(name, registration["version"])
    run = client.get_run(row.run_id)
    if str(row.status) != "READY" or run.info.status != "FINISHED":
        raise ValueError("Incomplete candidate")
    if row.source != run.info.artifact_uri.rstrip("/") + "/bundle":
        raise ValueError("Unrelated artifact store")
    worker = dict(version=str(row.version), bundle_sha256=row.tags["bundle_sha256"], scope=row.tags["scope"])
    verify_readback(bundle, registration, worker)
    with TemporaryDirectory() as temp:
        path = Path(client.download_artifacts(row.run_id, "bundle", temp))
        check_parts(path, bundle)
        verify_base(checkpoint, (path / "base.json").read_bytes(), bundle["base_sha256"])
    return worker


def recover(report, plan, checks, restore):
    """Use only with a verified decision and an authorized serving owner's restore-and-probe hook."""
    if report["decision"] != "eligible_for_review":
        return "blocked"
    if checks.get("phase") != "after" or checks.get("run_sha256") != report["run_sha256"]:
        raise ValueError("Unrelated switch observations")
    candidate = gate._candidate_digest(plan)
    if report.get("candidate_bundle_sha256", candidate) != candidate:
        raise ValueError("Unrelated candidate")
    linked = dict(report, candidate_bundle_sha256=candidate)
    before = dict(checks, phase="before")
    if "after" not in before:
        raise ValueError("Missing observation")
    after = before.pop("after")
    if gate._switch_check(linked, plan, _encode(before)) != "precheck_passed":
        raise ValueError("Unverified precheck")
    if after is not None and not gate._recorded_probe(checks, "after", plan["probe_questions_sha256"]):
        raise ValueError("Malformed observation")
    status = gate._switch_check(linked, plan, _encode(checks))
    if status != "rollback_required":
        return status
    evidence = restore(plan["previous_bundle_sha256"])
    return gate._switch_check(linked, plan, _encode(dict(checks, phase="restored", restored=evidence)))
