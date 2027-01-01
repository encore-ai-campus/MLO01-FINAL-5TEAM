"""Offline pilot from captured turns. No inference, training or final benchmark output."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from .chat_capture import _checked_groups, _digest, verify_trace
from .comparison import _inputs, check_policy
from .final_audit import DIGEST, FINAL, MODES, _aligned_contexts, _metrics, _result, read_questions
from .generation import Interpretation, _parse
from .selection import _text
from .timing import _keys


def _subset(bank, ids):
    by_id = {q["id"]: q for q in bank}
    if not isinstance(ids, list) or not 0 < len(ids) < len(by_id):
        raise ValueError("Select a nonempty proper subset of the final bank")
    if any(not _text(k) or k not in by_id for k in ids) or len(set(ids)) != len(ids):
        raise ValueError("Unknown or repeated question ID")
    return [by_id[k] for k in ids]


def plan(contract, bank, ids, mode):
    """Give the collector inputs only. Preserve order and the previous question."""
    if mode not in ("mock", "measured"):
        raise ValueError("Expected mock or measured")
    inputs = _inputs(_subset(bank, ids))
    data = dict(scope="pilot", mode=mode, final_sha256=DIGEST, generation_sha256=contract.generation_sha256,
                methods=list(MODES), question_ids=list(ids), inputs=inputs)
    return dict(data, plan_sha256=_digest(data))


def capture(manifest, method, question_id, version, row):
    """Wrap one independently traced request at collection time. Do not synthesize trace fields."""
    if method not in MODES or question_id not in manifest["inputs"]:
        raise ValueError("Unexpected method or question ID")
    if not _text(version) or version.strip() != version:
        raise ValueError("Missing worker version")
    if row.get("content") != manifest["inputs"][question_id]["content"]:
        raise ValueError("Wrong pilot input")
    if "trace" not in row:
        raise ValueError("Missing capture trace")
    verify_trace(row, version)
    return dict(mode=manifest["mode"], plan_sha256=manifest["plan_sha256"], method=method,
                question_id=question_id, version=version, row=row)


def _collect(manifest, lines):
    records = {}
    for i, item in enumerate(lines, 1):
        try:
            _keys(item, {"mode", "plan_sha256", "method", "question_id", "version", "row"})
            method, key, version = item["method"], item["question_id"], item["version"]
            if item != capture(manifest, method, key, version, item["row"]):
                raise ValueError("Different plan or capture mode")
            group = records.setdefault(method, dict(version=version, rows={}))
            if version != group["version"] or key in group["rows"]:
                raise ValueError("Version changed or row repeated")
            group["rows"][key] = item["row"]
        except (AttributeError, TypeError, KeyError, ValueError) as exc:
            raise ValueError(f"Invalid pilot record at line {i}: {exc}") from exc
    for method in MODES:
        missing = [k for k in manifest["question_ids"] if k not in records.get(method, {}).get("rows", {})]
        if missing:
            raise ValueError(f"Missing {method} rows: {', '.join(missing)}")
    return records


def _report(contract, questions, group, originals, policy):
    details = {}
    for q in questions:
        key = q["id"]
        row = group["rows"][key]
        result = _result(contract, q, row, policy)
        result.pop("call_id")
        log = originals[key]["log"]
        failure = row["output"]["failure"] if isinstance(row["output"], dict) else None
        details[key] = dict(result, screen=row["screen"], route=log["mode"] if log else None,
                            interpretation_failure=failure)
    return dict(metrics=_metrics(list(details.values())), questions=details)


def check(contract, bank, manifest, lines, policy=None):
    """Run the same evidence and grading rules without relaxing the 80-question gate."""
    if manifest != plan(contract, bank, manifest["question_ids"], manifest["mode"]):
        raise ValueError("Plan does not match the verified inputs")
    questions = _subset(bank, manifest["question_ids"])
    if policy is not None:
        labels = {q["id"]: q["expected"] for q in bank if q["kind"] != "situation"}
        check_policy(policy, labels, DIGEST)
    records = _collect(manifest, lines)
    groups = _checked_groups(questions, records, True)
    _aligned_contexts(manifest["inputs"], groups)
    methods = {m: _report(contract, questions, groups[m], records[m]["rows"], policy) for m in MODES}
    received = all(not r["metrics"]["no_response"]["numerator"] for r in methods.values())
    return dict(scope="pilot", final_evaluation=False, mode=manifest["mode"], plan_sha256=manifest["plan_sha256"],
                rows=len(questions) * len(MODES), all_responses=received, methods=methods)


def _run(args):
    contract = Interpretation(catalog_path=args.catalog)
    bank = read_questions(contract, FINAL.read_bytes())
    if args.action == "plan":
        return plan(contract, bank, args.ids, args.mode)
    manifest = _parse(args.plan.read_text(encoding="utf8"))
    raw = args.records.read_bytes()
    policy = args.policy.read_bytes() if args.policy else None
    lines = (_parse(line) for line in raw.decode().split("\n") if line.strip())
    result = check(contract, bank, manifest, lines, _parse(policy.decode()) if policy else None)
    result.update(capture_sha256=hashlib.sha256(raw).hexdigest(),
                  policy_sha256=hashlib.sha256(policy).hexdigest() if policy else None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("plan")
    create.add_argument("--mode", choices=("mock", "measured"), required=True)
    create.add_argument("--ids", nargs="+", required=True)
    audit = actions.add_parser("check")
    audit.add_argument("plan", type=Path)
    audit.add_argument("records", type=Path)
    audit.add_argument("--policy", type=Path)
    for command in (create, audit):
        command.add_argument("--catalog", required=True)
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write((json.dumps(_run(args), ensure_ascii=False, allow_nan=False) + "\n").encode())
    except (OSError, ImportError, TypeError, KeyError, AttributeError, OverflowError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
