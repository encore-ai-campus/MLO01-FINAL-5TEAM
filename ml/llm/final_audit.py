"""Offline final evaluation of identical, independently captured recommendation contexts."""
import argparse
import hashlib
import json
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


def recoveries(contract, cases):
    _keys(cases, {"reason_error", "unknown", "timeout", "invalid"})
    result = {}
    for key, row in cases.items():
        _keys(row, {"elapsed_ms", "interpretation_ms", "interpretation", "before", "after",
                    "dictionary", "screen", "fixed"})
        elapsed = _duration(row["elapsed_ms"])
        if type(row["dictionary"]) is not bool or type(row["fixed"]) is not bool:
            raise ValueError("Expected boolean recovery observations")
        if _duration(row["interpretation_ms"]) > elapsed:
            raise ValueError("Interpretation outside request")
        for ids in (row["before"], row["after"]):
            if not isinstance(ids, list) or not all(map(_text, ids)) or len(set(ids)) != len(ids):
                raise ValueError("Expected ordered product IDs")
        result[key] = elapsed <= 5000 and _route(contract, key, row)
    return result


def _process(args, report, contract, questions):
    raw = sys.stdin.buffer.read()
    data = _parse(raw.decode("utf8"))
    _keys(data, {"mode", "final_sha256", "records"})
    if data["mode"] not in ("mock", "measured") or data["final_sha256"] != DIGEST:
        raise ValueError("Missing mode or wrong bank")
    report.update(mode=data["mode"], capture_sha256=hashlib.sha256(raw).hexdigest())
    if args.action == "faults":
        report["cases"] = recoveries(contract, data["records"])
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
    args = parser.parse_args()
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
