"""Offline final evaluation of identical, independently captured recommendation contexts."""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .comparison import _inputs, check_policy
from .generation import Interpretation, OutputError, _parse
from .question_bank import BANK
from .scoring import _ratio
from .selection import ALL_KINDS, _compare, _text, _validate_label
from .timing import _keys

FINAL = BANK.with_name("final_evaluation.json")
DIGEST = "a0e9260c4614bee84c14aa06613fc2afb606afe28c5a5a24adf6f385aceb3205"
MODES = ("rule", "base", "lora")


def read_questions(contract, raw):
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Wrong final question bank")
    bank = _parse(raw.decode("utf8"))
    rows = bank["questions"]
    if bank["purpose"] != "final_evaluation" or len(_inputs(rows)) != 80:
        raise ValueError("Expected 80 final questions")
    if Counter(_validate_label(contract, r)["intent"] for r in rows) != dict.fromkeys(ALL_KINDS, 20):
        raise ValueError("Expected 20 reviewed questions per kind")
    return rows


def _duration(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected nonnegative integer milliseconds")
    return value


def _context(items):
    if not isinstance(items, list):
        raise ValueError("Missing ranked items")
    seen = set()
    for item in items:
        _keys(item, {"id", "evidence"})
        key = item["id"]
        if not _text(key) or key != key.strip() or key in seen or not _text(item["evidence"]):
            raise ValueError("Missing or duplicate product or evidence")
        seen.add(key)
    return hashlib.sha256(json.dumps(items, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _verify(row, digest, calls):
    _keys(row, {"input_sha256", "products", "elapsed_ms", "screen", "output", "fixed", "call_id"})
    key = row["call_id"]
    if not _text(key) or key != key.strip() or key in calls or row["input_sha256"] != digest:
        raise ValueError("Duplicate call or changed question")
    calls.add(key)
    _duration(row["elapsed_ms"])
    if row["screen"] not in ("products", "clarification", "no_response", "empty"):
        raise ValueError("Unknown screen")
    if type(row["fixed"]) is not bool or (row["fixed"] and row["screen"] != "products"):
        raise ValueError("Invalid fixed wording flag")
    if row["screen"] == "products" and not row["products"]:
        raise ValueError("No underlying product list")
    return _context(row["products"])


def _matched(question, actual, policy):
    label = question["expected"]
    if question["kind"] == "situation":
        selected = set(actual["categories"])
        required = set(question["required"])
        allowed = required.union(question["optional"])
        if not required <= selected <= allowed or bool(allowed) != bool(selected):
            return "mismatched", "categories"
        label = dict(label, categories=actual["categories"])
    for change in actual["changes"]:
        if (change["field"], change["name"], change["unit"]) == ("attribute", "좌석 수", "인"):
            change["unit"] = "개"
    order = policy["comparison_order"].get(question["id"]) if policy else None
    return _compare(label, actual, policy, order)


def _judge(contract, question, output, policy):
    if isinstance(output, dict):
        _keys(output, {"failure"})
        if output["failure"] not in ("timeout", "failed", "refused", "truncated"):
            raise ValueError("Unknown failure")
        return "mismatched", output["failure"]
    if not isinstance(output, str):
        raise ValueError("Expected raw reply or explicit failure")
    try:
        return _matched(question, contract.validate(output), policy)
    except OutputError as exc:
        return "mismatched", exc.reason


def _result(contract, question, row, policy):
    status, reason = _judge(contract, question, row["output"], policy)
    unsupported = question["kind"] == "situation" and not (question["required"] or question["optional"])
    wanted = "clarification" if unsupported else "products"
    if row["screen"] != wanted:
        status, reason = "mismatched", "screen"
    return dict(kind=question["kind"], status=status, reason=reason,
                clarification=unsupported and row["screen"] == "clarification",
                no_response=row["screen"] == "no_response", fixed=row["fixed"],
                elapsed_ms=row["elapsed_ms"], call_id=row["call_id"])


def _metrics(rows):
    counts = Counter(r["status"] for r in rows)
    success = _ratio(counts["matched"], len(rows))
    if counts["pending"]:
        success["value"] = None
    rates = {k: _ratio(sum(r[k] for r in rows), len(rows)) for k in ("clarification", "no_response", "fixed")}
    return dict(**rates, success=success, pending=counts["pending"],
                within_5000_ms=all(not r["no_response"] and r["elapsed_ms"] <= 5000 for r in rows),
                over_5000_ms=sum(r["elapsed_ms"] > 5000 for r in rows))


def _link(questions, modes):
    inputs = _inputs(questions)
    if len(inputs) != 80 or Counter(r["kind"] for r in questions) != dict.fromkeys(ALL_KINDS, 20):
        raise ValueError("Incomplete evaluation")
    return _aligned_contexts(inputs, modes)


def _aligned_contexts(inputs, modes):
    _keys(modes, set(MODES))
    calls, contexts = set(), {}
    for group in modes.values():
        _keys(group, {"version", "rows"})
        if not _text(group["version"]) or group["version"] != group["version"].strip():
            raise ValueError("Missing or ambiguous version")
        _keys(group["rows"], inputs.keys())
        for key, row in group["rows"].items():
            digest = _verify(row, inputs[key]["sha256"], calls)
            if contexts.setdefault(key, digest) != digest:
                raise ValueError("Different products, ranks or evidence")
    if modes["base"]["version"] == modes["lora"]["version"]:
        raise ValueError("Model and adapter versions must be distinguishable")
    return contexts


def evaluate(contract, questions, modes, policy=None):
    contexts = _link(questions, modes)
    if policy is not None:
        labels = {r["id"]: r["expected"] for r in questions if r["kind"] != "situation"}
        check_policy(policy, labels, DIGEST)
    results = {}
    for mode in MODES:
        records = modes[mode]
        details = {}
        for q in questions:
            key = q["id"]
            detail = _result(contract, q, records["rows"][key], policy)
            details[key] = dict(detail, context_sha256=contexts[key])
        groups = {k: _metrics([d for d in details.values() if d["kind"] == k]) for k in ALL_KINDS}
        results[mode] = dict(version=records["version"], total=_metrics(list(details.values())),
                             by_kind=groups, questions=details)
    return results


def _bad_format(contract, raw):
    if not isinstance(raw, str):
        return False
    try:
        contract.validate(raw)
    except OutputError:
        return True
    return False


def _route(contract, case, row):
    before, after = row["before"], row["after"]
    if case == "reason_error":
        return (not row["dictionary"] and bool(before) and before == after
                and row["screen"] == "products" and row["fixed"])
    if row["dictionary"] is not True:
        return False
    if case == "unknown":
        return row["screen"] == "clarification" and not after and not row["fixed"]
    if row["screen"] != "products" or not after or before != after:
        return False
    if case == "timeout":
        elapsed = row["interpretation_ms"]
        return elapsed > 3000 or (elapsed == 3000 and row["interpretation"] is None)
    return _bad_format(contract, row["interpretation"])


def _service_route(key, row):
    if not row["dictionary"] or row["model_interpretation_called"] or row["interpretation"] is not None:
        return False
    if key == "unknown":
        return row["screen"] == "clarification" and not row["after"] and not row["fixed"]
    if row["screen"] != "products" or not row["before"] or row["before"] != row["after"]:
        return False
    if key == "reason_error":
        return row["explanation_failed"] and row["fixed"]
    return not row["server_running"]


def _fault_fields(key, row, service):
    fields = {"elapsed_ms", "interpretation_ms", "interpretation", "before", "after",
              "dictionary", "screen", "fixed"}
    flags = {"dictionary", "fixed"}
    if service:
        flags.add("model_interpretation_called")
        if key == "reason_error":
            flags.add("explanation_failed")
    if key == "server_off":
        fields.add("outage_sha256")
        flags.add("server_running")
    fields.update(flags)
    _keys(row, fields)
    if any(type(row[field]) is not bool for field in flags):
        raise ValueError("Expected boolean recovery observations")
    if key == "server_off":
        digest = row["outage_sha256"]
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Expected server state and outage evidence digest")


def _fault_row(key, row, service):
    _fault_fields(key, row, service)
    if row["screen"] not in ("products", "clarification", "empty", "no_response"):
        raise ValueError("Unknown screen")
    if _duration(row["interpretation_ms"]) > _duration(row["elapsed_ms"]):
        raise ValueError("Interpretation outside request")
    for ids in (row["before"], row["after"]):
        if not isinstance(ids, list) or not all(map(_text, ids)) or len(set(ids)) != len(ids):
            raise ValueError("Expected ordered product IDs")


def recoveries(contract, cases):
    service = isinstance(cases, dict) and "server_off" in cases
    required = {"server_off"} if service else {"timeout", "invalid"}
    _keys(cases, {"reason_error", "unknown"} | required)
    result = {}
    for key, row in cases.items():
        _fault_row(key, row, service)
        valid = _service_route(key, row) if service else _route(contract, key, row)
        result[key] = row["elapsed_ms"] <= 5000 and valid
    return result


def _verify_outage(records, mode, outage):
    if mode not in ("measured", "mock") or not isinstance(records, dict):
        raise ValueError("Invalid fault capture")
    if mode == "measured" and "server_off" not in records:
        raise ValueError("Missing server_off observation")
    if mode == "measured" and outage is None:
        raise ValueError("Missing outage evidence file")
    if outage is not None:
        if "server_off" not in records:
            raise ValueError("No server_off observation for outage file")
        raw = outage.read_bytes()
        if not raw.strip() or hashlib.sha256(raw).hexdigest() != records["server_off"].get("outage_sha256"):
            raise ValueError("Changed outage evidence")


def fault_report(contract, records, mode, outage=None):
    """Keep legacy model-interpretation regressions separate from service observations."""
    _verify_outage(records, mode, outage)
    cases = recoveries(contract, records)
    details = {}
    for key, row in records.items():
        fixed = row["fixed"] and row["screen"] == "products" and bool(row["after"])
        details[key] = dict(screen=row["screen"], elapsed_ms=row["elapsed_ms"], fixed=fixed,
                            dictionary=row["dictionary"], interpretation_ms=row["interpretation_ms"])
        for field in ("model_interpretation_called", "explanation_failed"):
            if field in row:
                details[key][field] = row[field]
    complete = "server_off" in cases
    if complete:
        off = records["server_off"]
        details["server_off"].update(server_running=off["server_running"], outage_sha256=off["outage_sha256"])
    total = len(details)
    summary = dict(complete=complete, all_passed=complete and all(cases.values()),
                   passed=_ratio(sum(cases.values()), total),
                   fixed=_ratio(sum(d["fixed"] for d in details.values()), total),
                   screens=dict(Counter(d["screen"] for d in details.values())),
                   over_5000_ms=sum(d["elapsed_ms"] > 5000 for d in details.values()))
    return dict(scope="service" if complete else "regression", cases=cases, details=details, summary=summary)


def _process(args, report, contract, questions):
    raw = sys.stdin.buffer.read()
    data = _parse(raw.decode("utf8"))
    _keys(data, {"mode", "final_sha256", "records"})
    if data["mode"] not in ("mock", "measured") or data["final_sha256"] != DIGEST:
        raise ValueError("Missing mode or wrong bank")
    report.update(mode=data["mode"], capture_sha256=hashlib.sha256(raw).hexdigest())
    if args.action == "faults":
        report.update(fault_report(contract, data["records"], data["mode"], args.outage))
        return
    if data["mode"] != "mock":
        raise ValueError("Use chat_capture score with per-request evidence for measured data")
    policy = args.policy.read_bytes() if args.policy else None
    report["policy_sha256"] = hashlib.sha256(policy).hexdigest() if policy else None
    report["models"] = evaluate(contract, questions, data["records"],
                                _parse(policy.decode("utf8")) if policy else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inputs", "score", "faults"])
    parser.add_argument("catalog")
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--outage", type=Path, help="Server stop record for the faults check")
    args = parser.parse_args()
    if args.outage and args.action != "faults":
        parser.error("--outage is only valid for faults")
    try:
        contract = Interpretation(catalog_path=args.catalog)
        questions = read_questions(contract, FINAL.read_bytes())
        report = dict(final_sha256=DIGEST, generation_sha256=contract.generation_sha256)
        if args.action == "inputs":
            report["inputs"] = _inputs(questions)
        else:
            _process(args, report, contract, questions)
        sys.stdout.buffer.write((json.dumps(report, ensure_ascii=False) + "\n").encode())
    except (KeyError, ImportError, ValueError, OSError, TypeError, AttributeError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
