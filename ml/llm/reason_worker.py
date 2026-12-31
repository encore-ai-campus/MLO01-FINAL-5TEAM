"""Worker entry point for one published day. The caller owns storage and the replay clock."""
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
from time import monotonic_ns

from .daily_bridge import DailyCallbacks, publish_day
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


def publisher(client, available_at):
    """Use the data owner's publisher and its replay-time clock after generation."""
    from data08 import publish_home_reasons as pub

    def send(day, rows, *, sources, generate):
        return pub.publish(client, day, rows, sources=sources, batch=pub.Batch(generate, available_at))
    return send


def execute(source, rows, plan, sources, publish):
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


def run_day(source, rows, sources, publish, directory):
    """Use a new per-attempt directory, including when recovering from a timeout."""
    root = Path(directory)
    root.mkdir(exist_ok=False)
    pin = os.environ["ML_HOME_VERSION_SHA256"]
    plan = load_plan(Path(os.environ["ML_HOME_VERSION_FILE"]).read_bytes(), pin)
    status = dict(generation=plan.version, version_sha256=pin, status="unconfirmed", calls=[])
    try:
        result = _execute(source, rows, plan, sources, (publish, status["calls"]))
        status.update(result, status="confirmed")
        return result
    except Exception as exc:
        status["failure"] = type(exc).__name__
        raise
    finally:
        (root / "receipt.json").write_bytes(json.dumps(status, allow_nan=False).encode())
