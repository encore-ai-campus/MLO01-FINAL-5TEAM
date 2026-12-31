"""Worker integration for the reviewed situation training cycle."""
import os
import subprocess
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from . import lora_job, lora_registry
from .adapter_cycle import _encode, run_cycle
from .generation import Interpretation
from .model_snapshot import verify_adapter


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
    if path.read_bytes() != data:
        raise ValueError("Worker file changed")
    return sha256(data).hexdigest()


def _package(root, contract, result):
    folder = root / "bundle"
    folder.mkdir()
    payload = lora_job.load_input(root, result["training_sha256"])
    source = Path(__file__).with_name("focused_prompt.py").read_bytes()
    prompt = dict(prefix=payload["prefix"], source=sha256(source).hexdigest())
    parts = dict(prompt=prompt, base={k: payload[k] for k in ("model", "revision", "files")},
                 generation=contract.structured_outputs()["json"], bundle=result["bundle"])
    for name, value in parts.items():
        _write(folder / (name + ".json"), _encode(value).encode())
    _write(folder / "adapter.json", (root / "trained.json").read_bytes())
    (folder / "adapter").mkdir()
    for name in lora_registry._FILES:
        _write(folder / "adapter" / name, (root / "adapter" / name).read_bytes())
    lora_registry.check_parts(folder, result["bundle"])
    return folder


class Worker:
    """compare(key, request, adapter_path_or_none) must use the reviewed comparison engine."""

    def __init__(self, root, checkpoint, compare, train_sha256):
        self.root = Path(root).resolve()
        self.checkpoint = Path(checkpoint).resolve(strict=True)
        self.compare = compare
        self.pin = train_sha256
        self.adapter = None

    def now(self):
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def train(self, payload):
        if sha256(payload).hexdigest() != self.pin:
            raise ValueError("Training not approved for this input")
        _write(self.root / "train.json", payload)
        lora_job.load_input(self.root, self.pin)
        keys = ("PATH", "HOME", "TMPDIR", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES", "SYSTEMROOT")
        env = {k: os.environ[k] for k in keys if k in os.environ}
        env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
        subprocess.run([sys.executable, "-B", "-m", "ml.llm.lora_job", str(self.root),
                        str(self.checkpoint), self.pin], cwd=Path(__file__).resolve().parents[2],
                       check=True, timeout=7200, env=env)
        raw = (self.root / "trained.json").read_bytes()
        self.adapter = verify_adapter(self.root / "adapter", raw, sha256(raw).hexdigest())
        return dict(training_sha256=self.pin, adapter_sha256=self.adapter)

    def freeze(self, raw):
        return _write(self.root / "plan.json", raw.encode())

    def complete(self, key, request, adapter):
        if not self.adapter or adapter not in (None, self.adapter):
            raise ValueError("Unexpected adapter")
        return self.compare(key, request, self.root / "adapter" if adapter else None)


def run_job(worker, catalog, spec_raw, spec_sha256):
    """Return local evidence only. Register separately after checking a successful task."""
    worker.root.mkdir(exist_ok=False)
    contract = Interpretation(catalog_path=catalog)
    result = run_cycle(contract, Path(catalog).read_bytes(), spec_raw, spec_sha256, worker)
    _write(worker.root / "spec.json", spec_raw.encode())
    for key in ("run", "report"):
        _write(worker.root / (key + ".json"), _encode(result[key]).encode())
    folder = _package(worker.root, contract, result)
    return result, folder
