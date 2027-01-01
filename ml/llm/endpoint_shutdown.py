"""Reconcile a retained IDLE listing with independently collected read-only evidence."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from .endpoint_audit import _COUNTS, _GPU, _PROBE, _summary
from .generation import _parse

_SETTINGS = dict(min=0, max=1, idleTimeout=60, initTimeout=900)


def _require(ok):
    if not ok:
        raise ValueError("Incomplete or conflicting shutdown evidence")


def _time(value):
    stamp = datetime.fromisoformat(value.replace(" UTC", "+00:00").replace("Z", "+00:00"))
    _require(stamp.utcoffset() is not None)
    return stamp


def _zero(value):
    return type(value) in (int, float) and value == 0


def _response(record, proof):
    reply, endpoint = proof["verified"], proof["after"]["id"]
    _require(reply["status"] == "response_verified" and reply["endpoint_id"] == endpoint)
    _require(record["request_sha256"] == _PROBE)
    for field in ("version_sha256", "response_sha256"):
        _require(re.fullmatch("[0-9a-f]{64}", record[field]))
    for field in ("request_sha256", "version_sha256", "response_sha256", "model"):
        _require(record[field] == reply[field])
    for row in (record, reply):
        _require(type(row["attempts"]) is int and row["attempts"] == 1)
        _require(row["http_status"] == 200 and row["stop"] is True)
    sent, done = (_time(record[k]) for k in ("sent_at_utc", "response_at_utc"))
    _require(sent == _time(reply["sent_at_utc"]) and done == _time(reply["response_at_utc"]))
    return sent, done


def _origin(record, after):
    # The original cluster wrapper retained response_verified on its specific polling timeout.
    if record["status"] == "response_verified":
        _require(record["error"] == "TimeoutError" and record["detail"] == "Scale to zero not observed")
        _require(record["endpoint_id"] == after["id"])
        return True
    _require(record["status"] == "idle_pending_evidence" and record["error"] == "IdleEvidenceRequired")
    _require(record["endpoint_sha256"] == sha256(after["id"].encode()).hexdigest())
    _require(record["image"] == after["image"] and record["idle_observed"] is False)
    return False


def _settings(proof, start):
    after = proof["after"]
    _require(after["more"] is False and _same_settings(after["settings"], _SETTINGS))
    _require(_zero(after["rate"]["current"]) and type(after["version"]) is int)
    changes = proof["changes"]
    if changes != []:
        _require(len(changes) == 1)
        change = changes[0]
        _require(change.get("id") == after["id"] and change["version"] == after["version"])
        _require(_same_settings(change["before"], dict(_SETTINGS, max=0)))
        _require(_same_settings(change["after"], _SETTINGS) and _time(change["time"]) < start)


def _same_settings(actual, expected):
    return actual == expected and all(type(v) is int for v in actual.values())


def _events(proof, sent, done):
    events = [(line, _time(t)) for t, line in proof["system"]]
    start, = [t for line, t in events if line.startswith("start container ")]
    stop, = [t for line, t in events if line.startswith("stop container ")]
    removed, = [t for line, t in events if line == "remove container"]
    _require(("start container for " + proof["after"]["image"] + ": begin", start) in events)
    _require(start < sent < done < stop < removed)
    _require((stop - done).total_seconds() >= _SETTINGS["idleTimeout"])
    _settings(proof, start)
    return start, stop, removed


def _state(summary):
    _require(all(type(summary[k]) is int and summary[k] in (0, 1) for k in ("total", *_COUNTS)))
    _require(sum(summary[k] for k in _COUNTS) == summary["total"])
    return next((k for k in _COUNTS if summary[k]), "empty")


def _timeline(rows, start):
    _require(rows and rows[0][1] == "empty" and rows[0][0] < start)
    _require(all(a[0] < b[0] for a, b in zip(rows, rows[1:])))
    _require(all(state in ("initializing", "running", "idle") for _, state in rows[1:]))


def _history(record, proof, done, start, stop):
    legacy = _origin(record, proof["after"])
    rows = []
    for item in record["observations"]:
        _require(type(item["version"]) is int and item["version"] == proof["after"]["version"])
        state = _state(dict(item["counts"], total=item["total"]))
        stamp = _time(item["at_utc"])
        if state != "empty":
            _require(item["gpu"] == _GPU)
            if not legacy or "worker_id" in item or stamp < done:
                _require(item["worker_id"] == proof["worker_id"])
        rows.append((stamp, state))
    _timeline(rows, start)
    _require(any(done < t < stop and state == "running" and item.get("worker_id") == proof["worker_id"]
                 for (t, state), item in zip(rows, record["observations"])))
    tail = [state for t, state in rows if t > stop]
    _require(len(tail) >= 2 and set(tail) == {"idle"})


def _sample(data, proof):
    total, version, counts = _summary(data)
    _require(data["pagination"]["hasNextPage"] is False)
    _require(version == proof["after"]["version"])
    state = _state(dict(counts, total=total))
    if total:
        worker, = data["workers"]
        _require(worker["id"] == proof["worker_id"] and worker["isStale"] is False)
        _require(worker["image"] == proof["after"]["image"] and type(worker["version"]) is int)
        _require(worker["version"] == version)
        _require(worker["gpuTypeId"] == _GPU and worker["status"] == state.upper())
        if "gpuCount" in worker:
            _require(type(worker["gpuCount"]) is int and worker["gpuCount"] == 1)
    return _time(data["current_time"]), state


def _same_run(samples, rows, start):
    # INITIALIZING can report a provisional start. Only compare the actual run.
    starts = set()
    for data, (_, state) in zip(samples, rows):
        if state in ("running", "idle"):
            starts.add(_time(data["workers"][0]["startedAt"]))
        elif starts:
            raise ValueError("Worker reinitialized")
    _require(len(starts) == 1 and rows[0][0] < min(starts) <= start)


def _spend(proof, done, start, stop, removed):
    rows = [_sample(s, proof) for s in proof["samples"]]
    _timeline(rows, start)
    _same_run(proof["samples"], rows, start)
    _require(any(done < t < stop and state == "running" for t, state in rows))
    _require(all(state == "idle" for t, state in rows if t > stop))
    _require(len(rows) >= 2 and removed < rows[-2][0] < rows[-1][0] <= _time(proof["after"]["time"]))
    _require(all(_zero(s["spendRate"]["current"]) for s in proof["samples"][-2:]))
    _require(_state(proof["after"]["workers"]) == "idle")


def confirm(record, proof):
    """Only confirm a stopped container. Never mutate or reclassify the original job."""
    try:
        _require(isinstance(proof["worker_id"], str) and proof["worker_id"].strip())
        sent, done = _response(record, proof)
        start, stop, removed = _events(proof, sent, done)
        _history(record, proof, done, start, stop)
        _spend(proof, done, start, stop, removed)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("Cannot confirm automatic shutdown") from None
    return dict(status="shutdown_verified", running=0, listed_idle=1, current_rate_usd=0,
                response_sha256=record["response_sha256"], container_stop_s=(stop-done).total_seconds(),
                removed_after_s=(removed-done).total_seconds())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("lifecycle", type=Path)
    args = parser.parse_args()
    print(json.dumps(confirm(_parse(args.record.read_text("utf8")), _parse(args.lifecycle.read_text("utf8")))))
