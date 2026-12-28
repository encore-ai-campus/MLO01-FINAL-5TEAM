"""Offline model selection. Export question text or grade complete, logged batches."""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from .generation import CATALOG_SHA256, Interpretation, OutputError, _parse, _read
from .scoring import _model_scores, _ratio, _answer
from .selection import _labels, _score, _summary, _text
from .timing import _keys, link, summarize

BANK = Path(__file__).resolve().parents[2] / "verification/llm-questions/model_selection.json"
BANK_SHA256 = "e0c8bf64fa7a467c405f93e0e0e61b3656afda0a230a0d2f4cd6c879bc9f9a70"


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _names(mapping, rejected, required):
    _keys(mapping, required)
    seen = set(required)
    for terms in [*mapping.values(), rejected]:
        if not isinstance(terms, list):
            raise ValueError("expected a list of expressions")
        for term in terms:
            if not _text(term) or term != term.strip() or term in seen:
                raise ValueError("ambiguous expression")
            seen.add(term)


def check_policy(policy, labels, digest):
    if not isinstance(policy, dict):
        raise ValueError("expected grading policy")
    _keys({k: v for k, v in policy.items() if k != "rejected"},
          {"selection_sha256", "aliases", "comparison_order"})
    if policy["selection_sha256"] != digest:
        raise ValueError("policy refers to a different question bank")
    order = policy["comparison_order"]
    _keys(order, {k for k, row in labels.items() if row["intent"] == "compare"})
    if any(v not in ("ordered", "any") for v in order.values()):
        raise ValueError("missing comparison direction")
    rejected = policy.get("rejected", {"brand": [], "category": []})
    _keys(policy["aliases"], {"brand", "category"})
    _keys(rejected, {"brand", "category"})
    changes = [change for label in labels.values() for change in label["changes"]]
    for field, mapping in policy["aliases"].items():
        required = {c["value"] for c in changes if c["field"] == field and c["value"] is not None}
        _names(mapping, rejected[field], required)


def _inputs(rows):
    result = {}
    for row in rows:
        content = {"question": row["question"]}
        if row["kind"] in ("follow_up", "compare"):
            content["previous_question"] = row["previous_question"]
        raw = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        result[row["id"]] = dict(content=content, sha256=_digest(raw))
    return result


def prepare_inputs(contract, selection_raw):
    bank = _parse(selection_raw)
    _labels(contract, bank)
    return dict(selection_sha256=_digest(selection_raw), inputs=_inputs(bank["questions"]))


def _format(contract, outputs):
    failures = Counter()
    objects = valid = 0
    for value in outputs.values():
        if not isinstance(value, str):
            failures[value["failure"]] += 1
            continue
        try:
            objects += int(isinstance(_parse(value), dict))
            contract.validate(value)
            valid += 1
        except OutputError as exc:
            failures[exc.reason] += 1
    return dict(json_object=_ratio(objects, len(outputs)), contract_valid=_ratio(valid, len(outputs)),
                failures=dict(failures))


def _report(contract, bank, labels, rows, policy):
    groups = {r["id"]: _answer({k: r[k] for k in ("required", "optional")}, contract.categories)
              for r in bank["questions"] if r["kind"] == "situation"}
    outputs = {k: row[2] for k, row in rows.items()}
    categories = _model_scores(contract, groups, {k: outputs[k] for k in groups})
    interpretations = _score(contract, labels, {k: outputs[k] for k in labels}, policy)
    details = interpretations["questions"]
    attrs = [k for k, label in labels.items() if any(c["field"] == "attribute" for c in label["changes"])]
    return dict(categories=categories, interpretations=interpretations,
                attributes=_summary(details[k]["status"] for k in attrs) if attrs else None,
                attribute_ids=attrs, latency=summarize(rows), **_format(contract, outputs))


def compare(contract, selection_raw, trace_raw, responses_raw, policy_raw=None):
    """Without a policy, preserve pending judgments for diagnostic use only."""
    bank = _parse(selection_raw)
    labels = _labels(contract, bank)
    digest = _digest(selection_raw)
    policy = None
    if policy_raw is not None:
        policy = _parse(policy_raw)
        check_policy(policy, labels, digest)
    trace = _parse(trace_raw)
    data = link(trace, _parse(responses_raw), _inputs(bank["questions"]))
    models = {name: _report(contract, bank, labels, rows, policy) for name, rows in data.items()}
    return dict(selection_sha256=digest, catalog_sha256=CATALOG_SHA256, generation_sha256=contract.generation_sha256,
                trace_sha256=_digest(trace_raw), responses_sha256=_digest(responses_raw), mode=trace["mode"],
                policy=policy, policy_sha256=_digest(policy_raw) if policy_raw else None, models=models,
                pending={k: [q for q, r in v["interpretations"]["questions"].items() if r["status"] == "pending"]
                         for k, v in models.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inputs", "score"])
    parser.add_argument("catalog")
    parser.add_argument("--bank", type=Path, default=BANK, help="path to the pinned question file")
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--policy", type=Path)
    args = parser.parse_args()
    try:
        contract = Interpretation(catalog_path=args.catalog)
        bank = _read(args.bank, BANK_SHA256, "selection").decode("utf-8")
        if args.action == "inputs":
            report = prepare_inputs(contract, bank)
        else:
            if not args.trace or not args.policy:
                parser.error("score requires --trace and --policy")
            report = compare(contract, bank, args.trace.read_bytes().decode("utf-8"),
                             sys.stdin.buffer.read().decode("utf-8"), args.policy.read_bytes().decode("utf-8"))
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    sys.stdout.buffer.write((json.dumps(report, ensure_ascii=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
