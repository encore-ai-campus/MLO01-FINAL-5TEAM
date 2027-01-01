"""One explicitly requested cluster smoke check. No resource or configuration mutations."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
from time import monotonic_ns, sleep

from libs.llm.reason_check import check_reason_text

from .generation import _parse
from .home_chat import _response

_PROBE = "65f283ecf58b7cbb1b2b24457a8dc6c7d78afba35e0aa11c197f6e579a2e5f77"
_COUNTS = ("running", "idle", "initializing", "throttled", "unhealthy")
_GPU = "NVIDIA GeForce RTX 4090"


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _pinned(folder, name, pin):
    raw = (folder / name).read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Changed handoff file")
    return raw


def load(folder, pin):
    version = _parse(_pinned(folder, "model-version.json", pin).decode())
    proposal = version["service_proposal"]
    config = _parse(_pinned(folder, "runpod-endpoint.json", proposal["endpoint_sha256"]).decode())
    raw = _pinned(folder, "home-check.json", _PROBE)
    if any(config[k] != proposal[k] for k in ("image", "entrypoint", "cmd")):
        raise ValueError("Different worker image or arguments")
    if config["workers"] != dict(min=0, max=1, idleTimeout=60, initTimeout=900):
        raise ValueError("Unapproved worker settings")
    if _parse(raw.decode())["model"] != version["model"]["model"]:
        raise ValueError("Different smoke model")
    return config, raw


def verify(actual, config, endpoint):
    """Compare the documented response representations. Never print the environment."""
    if actual.get("id") != endpoint:
        raise ValueError("Different endpoint")
    actual = actual.copy()
    if actual.get("args"):
        args = _parse(actual["args"])
        for key in ("entrypoint", "cmd"):
            if actual.setdefault(key, args[key]) != args[key]:
                raise ValueError("Inconsistent worker command")
    for name, expected in config.items():
        value = actual.get(name)
        if name == "gpu" and isinstance(value, dict) and value.get("allowedCudaVersions") == []:
            value = {k: v for k, v in value.items() if k != "allowedCudaVersions"}
        if json.dumps(value, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise ValueError("Unexpected endpoint setting: " + name)


def _summary(data):
    summary = data["summary"]
    total = summary["total"]
    counts = [summary.get(k) for k in _COUNTS]
    if any(type(v) is not int or v < 0 for v in [total, *counts]):
        raise ValueError("Invalid worker counters")
    page = data.get("pagination", {})
    if page.get("hasNextPage", False) is not False or page.get("nextCursor") or data.get("nextCursor"):
        raise ValueError("Partial worker list")
    if page.get("total", total) != total or page.get("returned", total) != total:
        raise ValueError("Inconsistent page size")
    if type(data["workers"]) is not list or total != len(data["workers"]) or sum(counts) != total or total > 1:
        raise ValueError("Inconsistent worker summary")
    version = data["endpointVersion"]
    if type(version) is not int:
        raise ValueError("Missing endpoint version")
    return total, version, dict(zip(_COUNTS, counts))


def observe(data, image):
    total, version, counts = _summary(data)
    result = dict(at_utc=_stamp(), total=total, version=version, counts=counts)
    if total:
        worker = data["workers"][0]
        if worker["version"] != version or worker["isStale"] is not False or worker["image"] != image:
            raise ValueError("Unexpected worker revision")
        if worker["gpuTypeId"] != _GPU or type(worker["gpuCount"]) is not int or worker["gpuCount"] != 1:
            raise ValueError("Different worker GPU")
        result["gpu"] = _GPU
        if "status" in worker and counts.get(worker["status"].lower()) != 1:
            raise ValueError("Worker state conflicts with counters")
        if "id" in worker:
            result["worker_id"] = worker["id"]
    return result


class IdleEvidenceRequired(TimeoutError):
    """The list contains only an idle worker. No shutdown claim without external proof."""


def wait_idle(read, image, history, pause):
    live = history[-1] if history else {}
    pause(60)
    for attempt in range(13):
        if attempt:
            pause(10)
        row = observe(read(), image)
        history.append(row)
        if row["version"] != live.get("version", row["version"]):
            raise ValueError("Worker version changed during cooldown")
        if not row["total"]:
            return
        if live.get("worker_id") and row.get("worker_id") != live["worker_id"]:
            raise ValueError("Worker changed during cooldown")
    if live.get("worker_id") and all(r["counts"]["idle"] == 1 for r in history[-2:]):
        raise IdleEvidenceRequired("Waiting for container and spend evidence")
    raise TimeoutError("Scale to zero not observed")


class StatusError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def exchange(host, path, key, body=None):
    conn = HTTPSConnection(host, timeout=115 if body else 25)
    try:
        conn.request("POST" if body else "GET", path, body=body,
                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        reply = conn.getresponse()
        if reply.status != 200:
            raise StatusError(reply.status)
        raw = reply.read(2**20 + 1)
        if len(raw) > 2**20:
            raise ValueError("Oversized response")
        return raw
    finally:
        conn.close()


def _ready(host, key):
    start = monotonic_ns()
    while monotonic_ns() - start < 900 * 10**9:
        try:
            exchange(host, "/health", key)
            return
        except StatusError as exc:
            if exc.status not in (502, 503, 504):
                raise
        except TimeoutError:
            pass
        sleep(10)
    raise TimeoutError("Readiness not observed")


def _reply(raw, model):
    text = _response(raw.decode(), model, set())
    if text.count("{브랜드}") != 1 or check_reason_text("viewed_brand", text) is not None:
        raise ValueError("Unverified home reason")
    result = dict(response_sha256=sha256(raw).hexdigest(), reason=text, model=model)
    usage = _parse(raw.decode()).get("usage") or {}
    for k in ("prompt_tokens", "completion_tokens"):
        if type(usage.get(k)) is int and usage[k] > 0:
            result[k] = usage[k]
    return result


def _probe(host, key, body, record):
    start = monotonic_ns()
    _ready(host, key)
    record["readiness_ns"] = monotonic_ns() - start
    record["attempts"] = 1
    record["sent_at_utc"] = _stamp()
    sent = monotonic_ns()
    try:
        raw = exchange(host, "/v1/chat/completions", key, body)
        record["response_at_utc"] = _stamp()
        record.update(_reply(raw, _parse(body.decode())["model"]))
        record.update(http_status=200, stop=True)
    finally:
        record["request_ns"] = monotonic_ns() - sent


def _cooldown(workers, image, record):
    try:
        wait_idle(workers, image, record["observations"], sleep)
    except IdleEvidenceRequired:
        return
    record["idle_observed"] = True


def _measure(endpoint, config, body, record):
    read_key = os.environ["RUNPOD_READ_KEY"]
    key = os.environ["RUNPOD_API_KEY"]
    if not all(re.fullmatch(r"[!-~]+", val) for val in (read_key, key)):
        raise ValueError("Missing scoped keys")
    path = "/v2/serverless/" + endpoint

    def read(suffix=""):
        return _parse(exchange("api.runpod.io", path + suffix, read_key).decode())

    def workers():
        return read("/workers")

    verify(read(), config, endpoint)
    image = config["image"]
    record["image"] = image
    history = record["observations"]
    history.append(observe(workers(), image))
    if history[0]["total"]:
        raise ValueError("Endpoint already in use")
    try:
        _probe(endpoint + ".api.runpod.ai", key, body, record)
        history.append(observe(workers(), image))
    finally:
        _cooldown(workers, image, record)
    online = history[1]["counts"]["running"] + history[1]["counts"]["idle"]
    if online != 1 or not history[1].get("gpu") or len({row["version"] for row in history}) != 1:
        raise ValueError("No matching live worker evidence")
    verify(read(), config, endpoint)
    if not record["idle_observed"]:
        record["status"] = "idle_pending_evidence"
        raise IdleEvidenceRequired("Reconcile with worker logs and spend before confirming")


def audit(folder, version_sha256, target):
    endpoint = os.environ["RUNPOD_ENDPOINT_ID"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", endpoint):
        raise ValueError("Invalid endpoint")
    config, body = load(folder, version_sha256)
    record = dict(started_at_utc=_stamp(), status="unconfirmed", attempts=0, observations=[],
                  version_sha256=version_sha256, request_sha256=_PROBE, idle_observed=False,
                  endpoint_sha256=sha256(endpoint.encode()).hexdigest())
    with target.open("xb") as stream:
        try:
            _measure(endpoint, config, body, record)
            record["status"] = "observed"
        except Exception as exc:
            record["error"] = type(exc).__name__
            if isinstance(exc, StatusError):
                record["http_status"] = exc.status
            raise
        finally:
            record["ended_at_utc"] = _stamp()
            stream.write(json.dumps(record, ensure_ascii=False, indent=2).encode())
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("handoff", type=Path)
    parser.add_argument("version_sha256")
    parser.add_argument("target", type=Path)
    parser.add_argument("--live", action="store_true", required=True, help="May start a billable worker")
    args = parser.parse_args()
    audit(args.handoff, args.version_sha256, args.target)
