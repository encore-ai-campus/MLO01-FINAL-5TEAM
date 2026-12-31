"""Operator-approved recovery for one interrupted home batch. No service calls here."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copyfileobj

from .daily_reasons import _text
from .day_guard import digest, finish_claim
from .generation import _parse


def _sha(raw):
    return sha256(raw).hexdigest()


def _load(path):
    return _parse(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Recovery:
    """The trusted caller supplies an independent pin for the reviewed, exact approval bytes."""
    failed: Path
    directory: Path
    approval: bytes
    approved_sha256: str
    response: bytes | None = None

    def verify(self, receipt, event):
        if not isinstance(self.approval, bytes) or _sha(self.approval) != self.approved_sha256:
            raise ValueError("Unapproved recovery")
        proof = _parse(self.approval.decode("utf-8"))
        expected = {"receipt_sha256", "request_id", "request_sha256", "reviewer",
                    "evidence_ref", "outcome", "response_sha256"}
        if not isinstance(proof, dict) or proof.keys() != expected:
            raise ValueError("Missing review evidence")
        _text(proof["reviewer"])
        _text(proof["evidence_ref"])
        if (proof["receipt_sha256"] != _sha(receipt) or proof["request_id"] != event["request_id"]
                or proof["request_sha256"] != event["request_sha256"]):
            raise ValueError("Approval belongs to another timed-out request")
        return self._resolution(proof)

    def _resolution(self, proof):
        if proof["outcome"] == "not_processed" and self.response is None and proof["response_sha256"] is None:
            return None
        if (proof["outcome"] != "response_recovered" or not isinstance(self.response, bytes)
                or not 0 < len(self.response) <= 2**20 or _sha(self.response) != proof["response_sha256"]):
            raise ValueError("Cannot establish a safe recovery outcome")
        return self.response.decode("utf-8")


def checkpoint(root, stream):
    """Persist only the response prefix of an interrupted attempt, never the request or credentials."""
    path = root / "responses.jsonl"
    stream.seek(0)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as output:
        copyfileobj(stream, output)
        output.flush()
        os.fsync(output.fileno())


def save_receipt(root, status):
    raw = json.dumps(status, allow_nan=False).encode()
    (root / "receipt.json").write_bytes(raw)
    if status.get("model_timeout") and status.get("failure") == "TimeoutError" and "recovery" not in status:
        report = status["preflight"]
        key = digest([report["replay_run_id"], report["cutoff_utc"]])
        path = root.parent / (".home-" + key) / "timeout.json"
        with path.open("xb") as marker:
            marker.write(json.dumps({"attempt": root.name, "receipt_sha256": _sha(raw)}).encode())


def _failed(review, claim, fingerprint):
    failed = Path(review.failed)
    if failed.is_symlink() or failed.resolve().parent != claim.parent.resolve() or claim.is_symlink():
        raise ValueError("Expected original attempt under the same durable parent")
    if _load(claim / "pending.json") != {"input": fingerprint}:
        raise RuntimeError("Day input or model changed")
    raw = (failed / "receipt.json").read_bytes()
    if _load(claim / "timeout.json") != {"attempt": failed.name, "receipt_sha256": _sha(raw)}:
        raise RuntimeError("Failure does not match this reservation")
    status = _parse(raw.decode("utf-8"))
    if (status.get("status") != "unconfirmed" or status.get("failure") != "TimeoutError"
            or status.get("model_timeout") is not True or not status.get("calls") or "recovery" in status):
        raise RuntimeError("No eligible transport timeout")
    if digest([status["preflight"]["input_sha256"], status["version_sha256"]]) != fingerprint:
        raise RuntimeError("Wrong original generation or evidence")
    return raw, status["calls"]


def _prefix(path, calls):
    with path.open("rb") as stream:
        for event in calls[:-1]:
            reply = _parse(stream.readline().decode("utf-8"))
            if not isinstance(reply, str) or _sha(reply.encode()) != event["response_sha256"]:
                raise ValueError("Damaged earlier response")
            yield reply
        if stream.read(1):
            raise ValueError("Unexpected additional response")


def reviewed_prefix(review, claim, fingerprint, count):
    raw, calls = _failed(review, claim, fingerprint)
    last = calls[-1]
    if len(calls) > count or len({event["request_id"] for event in calls}) != len(calls):
        raise ValueError("Inconsistent request ledger")
    if "response_sha256" in last or not re.fullmatch("[a-f0-9]{32}", last["request_id"]):
        raise ValueError("Expected a single unresolved request")
    recovered = review.verify(raw, last)
    replies = list(_prefix(Path(review.failed) / "responses.jsonl", calls))
    if recovered is not None:
        replies.append(recovered)
    return calls, replies


def resume_once(claim, fingerprint, read, send, decision):
    """Reserve at most one recovery even when approval is submitted concurrently."""
    if (claim / "confirmed.json").exists() or read() is not None:
        raise RuntimeError("Publication already exists, reconcile instead of resending")
    try:
        (claim / "recovery").mkdir()
    except FileExistsError as exc:
        raise RuntimeError("Recovery already reserved, do not reissue") from exc
    with (claim / "recovery" / "decision.json").open("xb") as output:
        output.write(json.dumps(decision, allow_nan=False).encode())
        output.flush()
        os.fsync(output.fileno())
    if read() is not None:
        raise RuntimeError("Publication changed while reserving recovery")
    return finish_claim(claim, fingerprint, read, send)
