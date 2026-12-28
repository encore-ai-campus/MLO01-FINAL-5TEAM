"""Compare category predictions on one shared question set. No model calls."""
from collections import Counter

from .generation import CATALOG_SHA256, Interpretation, OutputError, _parse


def _key_set(values, catalog):
    if not isinstance(values, list) or not all(isinstance(k, str) and k in catalog for k in values):
        raise ValueError("expected a list of confirmed category keys")
    keys = frozenset(values)
    if len(keys) != len(values):
        raise ValueError("duplicate answer key")
    return keys


def _answer(label, catalog):
    if not isinstance(label, dict) or label.keys() != {"required", "optional"}:
        raise ValueError("expected required and optional keys")
    required = _key_set(label["required"], catalog)
    optional = _key_set(label["optional"], catalog)
    if len(required) > 4 or required & optional:
        raise ValueError("impossible or overlapping answer")
    return required, required | optional


def _prediction(contract, response):
    if isinstance(response, str):
        try:
            return set(contract.validate(response)["categories"]), None
        except OutputError as exc:
            return None, exc.reason
    if isinstance(response, dict) and response.keys() == {"failure"}:
        if response["failure"] in ("timeout", "truncated", "refused", "failed"):
            return None, response["failure"]
    raise ValueError("expected raw message.content or an explicit request failure")


def _ratio(hits, total):
    return {"numerator": hits, "denominator": total, "value": hits / total if total else None}


def _model_scores(contract, questions, responses):
    if not isinstance(responses, dict) or questions.keys() != responses.keys():
        raise ValueError("question and response IDs must match")
    failures = Counter()
    hits = required_count = allowed_hits = predicted = exact = 0
    for qid, (required, allowed) in questions.items():
        required_count += len(required)
        selected, failure = _prediction(contract, responses[qid])
        if failure:
            failures[failure] += 1
            continue
        hits += len(required & selected)
        predicted += len(selected)
        allowed_hits += len(allowed & selected)
        # An optional-only question needs at least one key. Out of scope needs none.
        exact += int(required <= selected <= allowed and bool(selected) == bool(allowed))
    return {
        "group_accuracy": _ratio(hits, required_count),
        "precision": _ratio(allowed_hits, predicted),
        "exact_match_rate": _ratio(exact, len(questions)),
        "failures": dict(failures),
    }


def _check_ids(rows):
    if not isinstance(rows, dict) or not rows or any(not key or key != key.strip() for key in rows):
        raise ValueError("expected nonempty ID mapping")


def score_categories(contract: Interpretation, raw: str) -> dict:
    """Use the same pinned contract and answers for all models, including after tuning."""
    batch = _parse(raw)
    if not isinstance(batch, dict) or batch.keys() != {"questions", "models"}:
        raise ValueError("expected questions and models")
    _check_ids(batch["questions"])
    _check_ids(batch["models"])
    questions = {qid: _answer(label, contract.categories) for qid, label in batch["questions"].items()}
    return {
        "catalog_sha256": CATALOG_SHA256,
        "generation_sha256": contract.generation_sha256,
        "models": {name: _model_scores(contract, questions, responses)
                   for name, responses in batch["models"].items()},
    }
