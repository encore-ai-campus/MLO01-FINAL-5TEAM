"""Dedicated Linux GPU job. Start the loopback-only comparison after the trainer exits."""
from hashlib import sha256
from http.client import HTTPConnection
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
from time import monotonic, sleep

from . import lora_worker
from .adapter_cycle import _encode
from .generation import _parse
from .home_chat import _response

_HOST = "127.0.0.1"
_PORT = 8765


def _exchange(path, request):
    conn = HTTPConnection(_HOST, _PORT, timeout=115 if request is not None else 5)
    try:
        body = None if request is None else _encode(request).encode()
        conn.request("POST" if body else "GET", path, body=body, headers={"Content-Type": "application/json"})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"Comparison HTTP {reply.status}")
        raw = reply.read(2**20 + 1)
        if len(raw) > 2**20:
            raise ValueError("Oversized response")
        return _parse(raw.decode())
    finally:
        conn.close()


class Engine:
    def __init__(self, checkpoint, adapter, model, alias):
        self.checkpoint = checkpoint
        self.adapter = adapter
        self.model = model
        self.alias = alias
        self.seen = set()

    def command(self):
        binary = Path(sys.executable).with_name("vllm")
        return [str(binary), "serve", str(self.checkpoint), "--served-model-name", self.model,
                "--host", _HOST, "--port", str(_PORT), "--tokenizer", str(self.checkpoint),
                "--dtype", "float16", "--max-model-len", "6144", "--enforce-eager",
                "--enable-chunked-prefill", "--max-num-batched-tokens", "1024", "--max-num-seqs", "1",
                "--tensor-parallel-size", "1", "--seed", "0", "--enable-lora", "--generation-config", "vllm",
                "--gpu-memory-utilization", "0.90", "--structured-outputs-config", '{"backend":"xgrammar"}',
                "--enable-prefix-caching", "--quantization", "fp8_per_tensor",
                "--lora-modules", f"{self.alias}={self.adapter}", "--max-lora-rank", "8"]

    def ready(self, process):
        deadline = monotonic() + 900
        while monotonic() < deadline and process.poll() is None:
            try:
                rows = _exchange("/v1/models", None)["data"]
            except (ConnectionError, TimeoutError):
                sleep(2)
                continue
            if {row["id"] for row in rows} != {self.model, self.alias}:
                raise ValueError("Different model inventory")
            return
        raise RuntimeError("Comparison engine unavailable")

    def __call__(self, key, request, adapter):
        if not re.fullmatch(r"S(?:0[1-9]|10)", key) or adapter not in (None, self.adapter):
            raise ValueError("Invalid comparison route")
        expected = self.model if adapter is None else self.alias
        if request["model"] != expected:
            raise ValueError("Incorrect comparison model")
        packet = _exchange("/v1/chat/completions", request)
        return _response(_encode(packet), expected, self.seen)


def _start(engine):
    with socket.socket() as probe:
        probe.bind((_HOST, _PORT))
    keys = ("PATH", "HOME", "TMPDIR", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", VLLM_NO_USAGE_STATS="1", DO_NOT_TRACK="1")
    return subprocess.Popen(engine.command(), start_new_session=True, env=env)


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=10)


def runner_config(base):
    return dict(model=base["model"], revision=base["revision"], candidate="situation321",
                order=["base", "candidate"], timeout_seconds=115, gpu="NVIDIA GeForce RTX 4090",
                runner_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                trainer_sha256=sha256(Path(__file__).with_name("lora_job.py").read_bytes()).hexdigest())


def run_local(root, checkpoint, catalog, spec_sha256, training_sha256):
    """The caller provisions a dedicated machine with an independent shutdown deadline."""
    root = Path(root).resolve()
    raw = (root / "approved.json").read_bytes()
    if os.name != "posix" or sha256(raw).hexdigest() != spec_sha256:
        raise ValueError("Expected an approved Linux GPU job")
    spec = _parse(raw.decode())
    config = runner_config(spec["base"])
    if spec["settings"]["engine"] != config:
        raise ValueError("Different comparison recipe")
    params = spec["settings"]["parameters"]
    if params.get("max_tokens") != 2048 or params.get("chat_template_kwargs") != {}:
        raise ValueError("Different generation limits")
    work = root / "attempt"
    engine = Engine(Path(checkpoint).resolve(strict=True), work / "adapter", config["model"], config["candidate"])
    process = None

    def compare(key, request, adapter):
        nonlocal process
        if process is None:
            process = _start(engine)
            engine.ready(process)
        if process.poll() is not None:
            raise RuntimeError("Comparison engine exited")
        return engine(key, request, adapter)

    worker = lora_worker.Worker(work, checkpoint, compare, training_sha256)
    try:
        return lora_worker.run_job(worker, catalog, raw.decode(), spec_sha256)
    finally:
        if process is not None:
            _stop(process)
