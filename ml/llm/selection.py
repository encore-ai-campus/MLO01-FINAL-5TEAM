"""Offline, per-question comparison of structured interpretations, excluding situation scores."""
import hashlib
import json
from collections import Counter, defaultdict

from .generation import CATALOG_SHA256, Interpretation, OutputError, _parse
from .scoring import _answer, _check_ids

KINDS = ("filter", "follow_up", "compare")
ALL_KINDS = ("situation", *KINDS)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _refs(refs):
    return [(item["by"], item["position"], item["name"]) for item in refs]


def _validate_comparison(label):
    refs = _refs(label["references"])
    if len(refs) < 2 or len(set(refs)) != len(refs) or any(ref[0] == "recent_viewed" for ref in refs):
        raise ValueError("expected separate comparison targets")
    if label["scope"] != "previous_results" or label["sort"] != "keep":
        raise ValueError("invalid comparison context")


def _validate_label(contract, row):
    kind = row.get("kind")
    if kind not in ALL_KINDS or row.get("human_checked") is not True:
        raise ValueError("invalid kind or unchecked label")
    if row.get("source") not in ("llm_draft", "llm_draft_edited", "human"):
        raise ValueError("invalid source")
    if kind in ("follow_up", "compare") and not _text(row.get("previous_question")):
        raise ValueError("missing previous question")
    label = contract.validate(json.dumps(row.get("expected"), ensure_ascii=False))
    if label["intent"] != kind:
        raise ValueError("label intent mismatch")
    if kind == "compare":
        _validate_comparison(label)
    if kind == "situation":
        required, allowed = _answer({k: row.get(k) for k in ("required", "optional")}, contract.categories)
        keys = set(label["categories"])
        if not required <= keys <= allowed or bool(keys) != bool(allowed):
            raise ValueError("invalid situation example")
    return label


def _labels(contract, bank):
    if not isinstance(bank, dict) or bank.get("schema_version") != "llm-questions.v1":
        raise ValueError("invalid question schema")
    rows = bank.get("questions")
    if bank.get("purpose") != "model_selection" or not isinstance(rows, list):
        raise ValueError("expected model selection questions")
    labels, seen = {}, set()
    for row in rows:
        if not isinstance(row, dict) or not _text(row.get("id")) or not _text(row.get("question")):
            raise ValueError("invalid question")
        qid, text = row["id"], row["question"].strip()
        if qid != qid.strip() or qid in labels or text in seen:
            raise ValueError("duplicate or ambiguous question")
        seen.add(text)
        labels[qid] = _validate_label(contract, row)
    if Counter(label["intent"] for label in labels.values()) != dict.fromkeys(ALL_KINDS, 10):
        raise ValueError("expected ten questions per kind")
    return {key: label for key, label in labels.items() if label["intent"] in KINDS}


def _group(changes):
    groups = defaultdict(list)
    for change in changes:
        groups[(change["field"], change["name"])].append(change)
    return groups


def _value_change(left, right, policy):
    field = left["field"]
    if field not in ("category", "brand") or dict(left, value=right["value"]) != right:
        return "conditions"
    if policy is None:
        return "alias"
    if left["value"] is None or right["value"] is None:
        return "conditions"
    names = policy["aliases"][field]
    value = right["value"]
    if value in names[left["value"]]:
        return None
    if value in names or any(value in variants for variants in names.values()):
        return "conditions"
    if value in policy.get("rejected", {}).get(field, []):
        return "conditions"
    return "alias"


def _check_changes(expected, actual, policy):
    wanted, got = _group(expected), _group(actual)
    if wanted.keys() != got.keys():
        return "conditions"
    unresolved = False
    for key, entries in wanted.items():
        if len(entries) != len(got[key]):
            return "conditions"
        for left, right in zip(entries, got[key], strict=True):
            if left == right:
                continue
            result = _value_change(left, right, policy)
            if result == "conditions":
                return "conditions"
            unresolved |= result == "alias"
    return "alias" if unresolved else None


def _compare(label, actual, policy=None, order=None):
    for field in ("intent", "scope", "sort", "categories"):
        if label[field] != actual[field]:
            return "mismatched", field
    changes = _check_changes(label["changes"], actual["changes"], policy)
    if changes == "conditions":
        return "mismatched", changes
    wanted, got = _refs(label["references"]), _refs(actual["references"])
    if wanted != got:
        if label["intent"] != "compare" or Counter(wanted) != Counter(got) or order == "ordered":
            return "mismatched", "references"
        if order != "any":
            return "pending", "reference_order"
    if changes:
        return "pending", changes
    return "matched", None


def _judge(contract, label, output, policy=None, order=None):
    if isinstance(output, str):
        try:
            actual = contract.validate(output)
        except OutputError as exc:
            return "mismatched", exc.reason
        return _compare(label, actual, policy, order)
    if isinstance(output, dict) and output.keys() == {"failure"}:
        if output["failure"] in ("timeout", "truncated", "refused", "failed"):
            return "mismatched", output["failure"]
    raise ValueError("expected raw content or a request failure")


def _summary(statuses):
    counts = Counter(statuses)
    n = sum(counts.values())
    return dict(matched=counts["matched"], mismatched=counts["mismatched"], pending=counts["pending"],
                total=n, accuracy=None if counts["pending"] else counts["matched"] / n)


def _score(contract, labels, responses, policy=None):
    if not isinstance(responses, dict) or labels.keys() != responses.keys():
        raise ValueError("expected the same thirty response IDs for every model")
    details = {}
    groups = defaultdict(list)
    for qid, label in labels.items():
        order = policy["comparison_order"].get(qid) if policy else None
        status, reason = _judge(contract, label, responses[qid], policy, order)
        kind = label["intent"]
        details[qid] = dict(kind=kind, status=status, reason=reason)
        groups[kind].append(status)
    return dict(total=_summary(row["status"] for row in details.values()),
                by_kind={kind: _summary(values) for kind, values in groups.items()}, questions=details)


def score_interpretations(contract: Interpretation, selection_raw: str, models_raw: str) -> dict:
    """Validate the whole bank and judge the thirty non-situation responses per model."""
    labels = _labels(contract, _parse(selection_raw))
    models = _parse(models_raw)
    _check_ids(models)
    return {
        "catalog_sha256": CATALOG_SHA256,
        "generation_sha256": contract.generation_sha256,
        "selection_sha256": hashlib.sha256(selection_raw.encode("utf8")).hexdigest(),
        "models": {name: _score(contract, labels, answers) for name, answers in models.items()},
    }
