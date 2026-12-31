"""One callable for an approved training task. Registration is separate from promotion."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .adapter_cycle import _encode
from .adapter_gate import evaluate_adapter
from .generation import Interpretation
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
