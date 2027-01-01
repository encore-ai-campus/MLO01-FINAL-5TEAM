"""One callable for an approved training task. Registration is separate from promotion."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .adapter_cycle import _encode, _inputs, _review
from .adapter_gate import _utc, evaluate_adapter
from .current_version import CurrentAudit
from .generation import Interpretation, _parse
from .lora_registry import read_worker, register
from .lora_worker import _write
from .situation_runner import run_local


@dataclass(frozen=True)
class Training:
    root: Path
    checkpoint: Path
    catalog: Path
    spec_sha256: str
    training_sha256: str


def confirm(task, result):
    folder = task.root / "attempt"
    if result["training_sha256"] != task.training_sha256 or result["spec_sha256"] != task.spec_sha256:
        raise ValueError("Unrelated comparison")
    for name in ("plan", "run", "report"):
        if (folder / (name + ".json")).read_bytes() != _encode(result[name]).encode():
            raise ValueError("Comparison artifact changed")
    plan = _encode(result["plan"])
    pin = sha256(plan.encode()).hexdigest()
    contract = Interpretation(catalog_path=task.catalog)
    score = evaluate_adapter(contract, plan, pin, _encode(result["run"]))
    if score != result["report"]:
        raise ValueError("Score mismatch")


def submit(task, client, experiment_id, model_name):
    result, folder = run_local(task.root, task.checkpoint, task.catalog, task.spec_sha256, task.training_sha256)
    confirm(task, result)
    registration = register(client, experiment_id, model_name, folder, result)
    receipt = dict(model_name=model_name, registration=registration, bundle=result["bundle"],
                   decision=result["report"]["decision"], run_sha256=result["report"]["run_sha256"])
    _write(folder.parent / "registration.json", _encode(receipt).encode())
    return receipt


def inspect_worker(client, receipt, checkpoint, target):
    """The receiving worker gets the expected receipt from the trusted task result."""
    record = read_worker(client, receipt["model_name"], receipt["registration"], receipt["bundle"], checkpoint)
    _write(target, _encode(record).encode())
    return record


def _verify_plan(task, spec, result):
    plan = result["plan"]
    _review(spec, _utc(result["run"]["started_at_utc"]))
    pins = ("selection", "base_review_sha256", "approval", "previous_bundle_sha256", "probe_questions_sha256")
    if any(plan[key] != spec[key] for key in pins):
        raise ValueError("Comparison differs from approved specification")
    contract = Interpretation(catalog_path=task.catalog)
    _, context, answers, payload = _inputs(contract, task.catalog.read_bytes(), spec)
    if context != plan["context"] or answers != plan["questions"]:
        raise ValueError("Changed comparison inputs")
    if (task.root / "attempt" / "train.json").read_bytes() != payload:
        raise ValueError("Training input differs from approved specification")
    result["training_sha256"] = sha256(payload).hexdigest()


def audit_current(task, client, alias, receipt):
    """Recheck a completed task and observe its registry alias without running the worker."""
    folder = task.root / "attempt"
    raw = (folder / "spec.json").read_bytes()
    if sha256(raw).hexdigest() != task.spec_sha256:
        raise ValueError("Changed task specification")
    if (folder / "registration.json").read_bytes() != _encode(receipt).encode():
        raise ValueError("Changed registration receipt")
    result = {key: _parse((folder / (key + ".json")).read_bytes().decode())
              for key in ("plan", "run", "report")}
    result["spec_sha256"] = task.spec_sha256
    _verify_plan(task, _parse(raw.decode()), result)
    confirm(task, result)
    return CurrentAudit(client, alias, receipt, result)
