"""Worker entry point for one published day. The caller owns storage and the replay clock."""
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
from time import monotonic_ns

from .daily_bridge import DailyCallbacks, _verify_receipt, publish_day
from .day_guard import digest, publish_once
from .day_inputs import check_day
from .generation import _parse
from .home_chat import ChatPlan
from .replay_input import from_day_close


@dataclass(frozen=True)
class DayInput:
    expected_run: str
    receipt: dict
    summary: bytes
    summary_sha256: str


def load_plan(raw, expected_sha256):
    """Pin the independent handoff document, including its service generation."""
    if not isinstance(raw, bytes) or sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Unapproved model version")
    doc = _parse(raw.decode("utf-8"))
    try:
        home = doc["home"]
        plan = ChatPlan(doc["model"]["model"], home["service_deployment"], 96, 0)
        if home["adapter"] is not None or home["service_generation_version"] != plan.version:
            raise ValueError("Wrong generation or adapter")
        expected = dict(model=plan.model, temperature=0, max_tokens=96, stream=False, n=1,
                        chat_template_kwargs={"enable_thinking": False})
        if home["params"] != expected or home["format"] != "home-template.v1":
            raise ValueError("Unexpected home generation settings")
        if plan.deployment != doc["version"] + "-" + doc["service_proposal"]["endpoint_sha256"]:
            raise ValueError("Wrong endpoint version")
    except (KeyError, TypeError):
        raise ValueError("Missing model version fields") from None
    return plan


def complete(request, env):
    """Single attempt on the RunPod load balancer. Never forward credentials on redirects."""
    endpoint = env.get("RUNPOD_ENDPOINT_ID", "")
    secret = env.get("RUNPOD_API_KEY", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", endpoint):
        raise ValueError("Invalid endpoint ID")
    if not re.fullmatch(r"[!-~]+", secret):
        raise ValueError("Missing or malformed endpoint credential")
    raw = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    conn = HTTPSConnection(endpoint + ".api.runpod.ai", timeout=115)
    try:
        conn.request("POST", "/v1/chat/completions", body=raw,
                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + secret})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Home generation HTTP status {response.status}")
        data = response.read(2**20 + 1)
        if len(data) > 2**20:
            raise ValueError("Oversized home generation response")
        return data.decode("utf-8")
    finally:
        conn.close()


def _hash(raw):
    return sha256(raw.encode("utf-8")).hexdigest()


def _transport(events):
    def send(request):
        raw = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        event = {"request_sha256": _hash(raw)}
        start = monotonic_ns()
        try:
            reply = complete(request, os.environ)
            event["response_sha256"] = _hash(reply)
            return reply
        finally:
            event["elapsed_ns"] = monotonic_ns() - start
            events.append(event)
    return send


def _text_field(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


@dataclass(frozen=True)
class _Publisher:
    client: object
    available_at: object
    module: object

    def edition(self, day):
        """Read the data08 v1 edition and index without writing any shared keys."""
        if self.client.connection_pool.connection_kwargs.get("db", 0) != 0:
            raise ValueError("Replay DB 0 required")
        prefix = "rec:home-reason:v1:" + _hash(day.replay_run_id)
        cutoff = str(int(day.cutoff_utc.timestamp()))
        fields = self.client.hgetall(prefix + ":" + cutoff)
        score = self.client.zscore(prefix + ":index", cutoff)
        if not fields and score is None:
            return None
        if not fields or score != int(cutoff):
            raise RuntimeError("Incomplete publication or cutoff index")
        values = {_text_field(k): _text_field(v) for k, v in fields.items()}
        meta = _parse(values.pop("_meta", ""))
        fingerprint = values.pop("_sha256", "")
        grouped = {k: _parse(v) for k, v in values.items()}
        metrics = {k: v for k, v in meta.items() if k not in ("available_at", "schema")}
        if meta.get("schema") != 1 or _hash(self.module.encode([metrics, grouped])) != fingerprint:
            raise RuntimeError("Damaged publication")
        _verify_receipt(day, dict(meta, published=True), meta.get("generated"))
        return digest([meta, fingerprint])

    def __call__(self, day, rows, *, sources, generate):
        batch = self.module.Batch(generate, self.available_at)
        return self.module.publish(self.client, day, rows, sources=sources, batch=batch)


def publisher(client, available_at):
    """Use the data owner's publisher and its replay-time clock after generation."""
    from data08 import publish_home_reasons as pub

    return _Publisher(client, available_at, pub)


def preflight_day(source, rows, plan, sources):
    """Validate the input without a model, Redis publisher, or attempt directory."""
    return check_day(source, rows, plan, sources).report


def execute(source, rows, plan, sources, publish):
    """A single attempt without durable retry handling. Batch jobs use run_day."""
    if isinstance(publish, _Publisher):
        checked = check_day(source, rows, plan, sources)
        rows, sources = checked.rows, checked.sources
        if publish.edition(checked.day) is not None:
            raise RuntimeError("Day already published")
    return _execute(source, rows, plan, sources, (publish, []))


def _execute(source, rows, plan, sources, output):
    """Bind the supplied day, product facts, and approved publisher. Never fall back to a stale day."""
    record = from_day_close(source.receipt, source.summary, source.summary_sha256,
                            expected_run=source.expected_run)
    publish, events = output
    callbacks = DailyCallbacks(_transport(events), publish)
    receipt = publish_day(record, rows, plan=plan, sources=sources, callbacks=callbacks)
    if receipt["published"] and receipt["generated"] != len(events):
        raise ValueError("Publication and model request counts differ")
    return dict(receipt=receipt, calls=events, summary_sha256=source.summary_sha256)


def _guarded(source, checked, plan, publish, attempt):
    root, status = attempt
    report = checked.report
    status["preflight"] = report
    key = digest([report["replay_run_id"], report["cutoff_utc"]])
    fingerprint = digest([report["input_sha256"], status["version_sha256"]])
    if not callable(getattr(publish, "edition", None)):
        raise ValueError("A verifiable publisher is required")

    def send():
        result = _execute(source, checked.rows, plan, checked.sources, (publish, status["calls"]))
        return result["receipt"]

    def read():
        return publish.edition(checked.day)

    receipt = publish_once(root.parent, key, fingerprint, read, send)
    _verify_receipt(checked.day, receipt, len(checked.rows))
    return dict(receipt=receipt, calls=status["calls"], summary_sha256=source.summary_sha256)


def run_day(source, rows, sources, publish, directory):
    """Use a new attempt directory under the same durable parent, including on retries."""
    root = Path(directory)
    root.mkdir(exist_ok=False)
    pin = os.environ["ML_HOME_VERSION_SHA256"]
    plan = load_plan(Path(os.environ["ML_HOME_VERSION_FILE"]).read_bytes(), pin)
    status = dict(generation=plan.version, version_sha256=pin, status="unconfirmed", calls=[])
    try:
        checked = check_day(source, rows, plan, sources)
        result = _guarded(source, checked, plan, publish, (root, status))
        status.update(result, status="confirmed")
        return result
    except Exception as exc:
        status["failure"] = type(exc).__name__
        raise
    finally:
        (root / "receipt.json").write_bytes(json.dumps(status, allow_nan=False).encode())
