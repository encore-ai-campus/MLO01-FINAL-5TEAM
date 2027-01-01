"""Audit captured chat turns offline. Never infer a model output from displayed products."""
import argparse
from hashlib import sha256
import json
import math
import re
import sys
from pathlib import Path

from .comparison import _digest as _input_digest, _inputs
from .final_audit import DIGEST, FINAL, MODES, evaluate, read_questions
from .generation import Interpretation, _parse
from .home_visits import audit_captures
from .selection import _text
from .timing import _keys


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _ms(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid duration")
    return value


def verify_trace(row, version):
    """Check a per-request capture receipt before scoring a measured turn."""
    trace = row.get("trace")
    _keys(trace, {"request_id", "version", "previous_applied", "interpretation_ms", "row_sha256"})
    payload = {k: v for k, v in row.items() if k != "trace"}
    if trace["request_id"] != row["call_id"] or trace["version"] != version:
        raise ValueError("Capture belongs to another request or version")
    if trace["row_sha256"] != _digest(payload):
        raise ValueError("Capture differs from the recorded turn")
    if trace["previous_applied"] is not ("previous_question" in row["content"]):
        raise ValueError("Previous question was not applied as requested")
    log = row["log"]
    duration = trace["interpretation_ms"]
    if log is None and duration is None:
        return payload
    if _ms(duration) > _ms(row["elapsed_ms"]):
        raise ValueError("Interpretation outside request")
    if log is not None:
        if duration > _ms(log["elapsed_ms"]) + 0.005:
            raise ValueError("Interpretation outside worker processing")
        if log["mode"] == "model" and duration > 3000:
            raise ValueError("Late model result was used instead of fallback")
    return payload


def _items(proof):
    if proof is None:
        return []
    if proof["schema_version"] != "evidence.v1":
        raise ValueError("Unexpected evidence format")
    return [dict(id=p["product_id"], evidence=_digest(p)) for p in proof["products"]]


def _price(product):
    values = [f["datum"]["value"] for f in product["facts"] if f["kind"] == "price"]
    if len(values) != 1 or not _text(values[0]):
        raise ValueError("Missing or ambiguous price")
    return values[0]


def _products(reply, log, evidence):
    if evidence is None or evidence["request_at_utc"] != log["request_at"] or evidence["intent"] != log["intent"]:
        raise ValueError("Evidence belongs to another request")
    shown = [[p["product_id"], _price(p)] for p in evidence["products"]]
    if not shown or log["shown"] != shown or reply["ids"] != [k for k, _ in shown]:
        raise ValueError("Products, ordering or prices differ")
    if "products" in reply and [[p["id"], p["price"]] for p in reply["products"]] != shown:
        raise ValueError("Different session response")
    reasons = reply["reasons"]
    _keys(reasons, set(reply["ids"]))
    if not all(map(_text, reasons.values())) or type(reply["explanation_fallback"]) is not bool:
        raise ValueError("Incomplete explanation")
    if "reason_failures" in log and bool(log["reason_failures"]) != reply["explanation_fallback"]:
        raise ValueError("Contradictory explanation record")
    return "products", reply["explanation_fallback"]


def _interpretation(log, output):
    if log["mode"] == "fallback":
        if log.get("interpret_error") == "TimeoutError" and output != {"failure": "timeout"}:
            raise ValueError("A late response is not a successful interpretation")
    elif log.get("intent"):
        if not isinstance(output, str) or _parse(output)["intent"] != log["intent"]:
            raise ValueError("Interpreter and worker disagree")


def _match_turn(row):
    for obj in (row["log"], row["reply"]):
        if obj is not None and obj.get("request_id", row["call_id"]) != row["call_id"]:
            raise ValueError("Wrong request ID")
    log = row["log"]
    if log is None:
        if row["reply"] is not None:
            raise ValueError("Missing worker log")
        return
    if log["question"] != row["content"]["question"]:
        raise ValueError("Unrelated turn")
    proof = row["evidence"]
    if proof is not None and proof["request_at_utc"] != log["request_at"]:
        raise ValueError("Evidence belongs to another request")
    if "previous_question" in log and log["previous_question"] != row["content"].get("previous_question"):
        raise ValueError("Wrong previous question")


def _display(row):
    reply, log = row["reply"], row["log"]
    if reply is None:
        return "no_response", False
    if not _text(reply["message"]):
        raise ValueError("Missing message")
    if _ms(log["elapsed_ms"]) > row["elapsed_ms"] + 0.005 or log["outcome"] != reply["mode"]:
        raise ValueError("Inconsistent worker clock or outcome")
    empty = reply["ids"] == [] and log["shown"] == []
    if empty and (reply.get("products") or reply.get("reasons")):
        raise ValueError("Items displayed despite empty IDs")
    if reply["mode"] == "clarify" and empty:
        _interpretation(log, row["output"])
        return "clarification", False
    if reply["mode"] not in ("local", "fallback", "model") or log["mode"] != reply["mode"]:
        raise ValueError("Invalid chat route")
    _interpretation(log, row["output"])
    if empty:
        return "empty", False
    return _products(reply, log, row["evidence"])


def convert(row, content):
    _keys(row, {"call_id", "content", "elapsed_ms", "output", "reply", "log", "evidence"})
    if row["content"] != content:
        raise ValueError("Wrong question or prior context")
    duration = math.ceil(_ms(row["elapsed_ms"]))
    _match_turn(row)
    screen, fixed = _display(row)
    pin = _input_digest(json.dumps(content, ensure_ascii=False, separators=(",", ":")))
    return dict(call_id=row["call_id"], input_sha256=pin, products=_items(row["evidence"]),
                elapsed_ms=duration, output=row["output"], screen=screen, fixed=fixed)


def _validate_route(mode, row):
    log = row["log"]
    if log is None:
        if row["reply"] is not None or not isinstance(row["output"], dict):
            raise ValueError("Missing failure record")
        return
    route = log["mode"]
    if route not in (("local",) if mode == "rule" else ("model", "fallback")):
        raise ValueError("Wrong source of interpretation")
    if route == "fallback" and not _text(log.get("interpret_error")):
        raise ValueError("Missing interpreter error")
    if route == "model" and not isinstance(row["output"], str):
        raise ValueError("Missing model reply")


def _effective(row, result):
    # A rejected provider message may still satisfy the common schema.
    # Keep the original capture unchanged; never award its fallback to that model.
    log = row["log"]
    if log and log["mode"] == "fallback" and isinstance(result["output"], str):
        result["output"] = {"failure": "failed"}
    return result


def _evidence_validator():
    from jsonschema import Draft202012Validator

    path = Path(__file__).resolve().parents[2] / "libs/llm/evidence.schema.json"
    return Draft202012Validator(_parse(path.read_text(encoding="utf8")))


def _groups(questions, captures, measured):
    _keys(captures, set(MODES))
    inputs = _inputs(questions)
    groups = {}
    for mode, capture in captures.items():
        _keys(capture, {"rows", "version"})
        _keys(capture["rows"], inputs.keys())
        rows = {}
        for key, row in capture["rows"].items():
            if measured:
                row = verify_trace(row, capture["version"])
            rows[key] = _effective(row, convert(row, inputs[key]["content"]))
            _validate_route(mode, row)
        groups[mode] = dict(rows=rows, version=capture["version"])
    return groups


def _checked_groups(questions, captures, measured):
    groups = _groups(questions, captures, measured)
    validator = _evidence_validator()
    for capture in captures.values():
        for row in capture["rows"].values():
            if row["evidence"] is not None and not validator.is_valid(row["evidence"]):
                raise ValueError("Invalid evidence.v1")
    return groups


def score(contract, questions, captures, policy=None, *, measured=False):
    groups = _checked_groups(questions, captures, measured)
    reports = evaluate(contract, questions, groups, policy)
    for mode, report in reports.items():
        for key, detail in report["questions"].items():
            log = captures[mode]["rows"][key]["log"]
            detail["route"] = log["mode"] if log else None
            detail["screen"] = groups[mode]["rows"][key]["screen"]
    return reports


def compare_home(records):
    _keys(records, {"off", "on"})
    results = {}
    for flag, record in records.items():
        _keys(record, {"batch", "ledger", "screens", "workload_sha256"})
        results[flag] = audit_captures(record["batch"], record["ledger"], record["screens"])
    pin = records["on"]["workload_sha256"]
    if not re.fullmatch("[0-9a-f]{64}", pin) or records["off"]["workload_sha256"] != pin:
        raise ValueError("Different load schedules")
    a, b = results["on"], results["off"]
    if a["batch_id"] == b["batch_id"] or a["visits"] != b["visits"] or a["replay_run_id"] != b["replay_run_id"]:
        raise ValueError("Unpaired home measurements")
    return dict(**results, workload_sha256=pin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["score", "home"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--catalog")
    parser.add_argument("--policy", type=Path)
    args = parser.parse_args()
    try:
        raw = args.file.read_bytes()
        data = _parse(raw.decode())
        _keys(data, {"mode", "records"} if args.action == "home" else {"mode", "records", "final_sha256"})
        if data["mode"] not in ("mock", "measured"):
            raise ValueError("Label mock and measured captures separately")
        result = dict(mode=data["mode"], capture_sha256=sha256(raw).hexdigest())
        if args.action == "home":
            result["home"] = compare_home(data["records"])
        else:
            if data["final_sha256"] != DIGEST:
                raise ValueError("Wrong final evaluation bank")
            contract = Interpretation(catalog_path=args.catalog)
            questions = read_questions(contract, FINAL.read_bytes())
            policy = args.policy.read_bytes() if args.policy else None
            result.update(final_sha256=DIGEST, generation_sha256=contract.generation_sha256,
                          policy_sha256=sha256(policy).hexdigest() if policy else None)
            result["models"] = score(contract, questions, data["records"],
                                     _parse(policy.decode()) if policy else None,
                                     measured=data["mode"] == "measured")
        sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode())
    except (OSError, ImportError, TypeError, KeyError, OverflowError, ValueError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
