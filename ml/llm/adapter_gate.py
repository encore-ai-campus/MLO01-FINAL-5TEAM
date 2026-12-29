"""Compare recorded base and situation-adapter replies. No training, model or registry calls."""
import argparse
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re

from .__main__ import emit
from .generation import CATALOG_SHA256, Interpretation, _parse, _read
from .scoring import score_categories
from .selection import _labels


BANK = Path(__file__).resolve().parents[2] / "verification/llm-questions/model_selection.json"
BANK_SHA256 = "e0c8bf64fa7a467c405f93e0e0e61b3656afda0a230a0d2f4cd6c879bc9f9a70"


def _fields(row, expected):
    if not isinstance(row, dict) or row.keys() != expected:
        raise ValueError("unexpected comparison fields")


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _sha(raw):
    return sha256(raw.encode("utf-8")).hexdigest()


def _selection_records(contract):
    bank = _parse(_read(BANK, BANK_SHA256, "selection").decode("utf-8"))
    _labels(contract, bank)
    rows = [row for row in bank["questions"] if row["kind"] == "situation"]
    inputs = [{"id": row["id"], "question": row["question"]} for row in rows]
    answers = {row["id"]: {key: row[key] for key in ("required", "optional")} for row in rows}
    return _sha(json.dumps(inputs, ensure_ascii=False, separators=(",", ":"))), answers


def _utc(value):
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("expected a UTC timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _approved_margin(approval, started):
    if approval is None:
        return None
    _fields(approval, {"approval_record", "approved_at_utc", "minimum_improvement", "improvement_unit"})
    ref, amount = approval["approval_record"], approval["minimum_improvement"]
    if not isinstance(ref, str) or not ref.strip() or _utc(approval["approved_at_utc"]) >= started:
        raise ValueError("approval must precede the comparison")
    if (approval["improvement_unit"] != "absolute_ratio" or not isinstance(amount, str)
            or not re.fullmatch(r"0\.[0-9]+|1(?:\.0+)?", amount) or Fraction(amount) <= 0):
        raise ValueError("expected a positive approved absolute gain up to one")
    return Fraction(amount)


def _validate_plan(contract, plan):
    pins = {"candidate_adapter_sha256", "previous_bundle_sha256", "probe_questions_sha256"}
    _fields(plan, pins | {"questions", "context", "selection", "base_review_sha256", "approval"})
    if not all(_digest(plan[name]) for name in pins):
        raise ValueError("missing adapter, prior bundle or probe identity")
    context = plan["context"]
    shared = {"questions_sha256", "base_sha256", "prompt_sha256", "settings_sha256",
              "catalog_sha256", "generation_sha256"}
    _fields(context, shared | {"purpose", "scope"})
    if context["purpose"] != "select" or context["scope"] != "situation":
        raise ValueError("only situation questions from model selection are eligible")
    if (not all(_digest(context[key]) for key in shared)
            or context["catalog_sha256"] != CATALOG_SHA256
            or context["generation_sha256"] != contract.generation_sha256):
        raise ValueError("invalid or different comparison context")


def _candidate_digest(plan):
    parts = {key: plan["context"][key] for key in ("base_sha256", "prompt_sha256", "generation_sha256")}
    parts["adapter_sha256"] = plan["candidate_adapter_sha256"]
    digest = _sha(json.dumps(parts, sort_keys=True, separators=(",", ":")))
    if digest == plan["previous_bundle_sha256"]:
        raise ValueError("candidate and previous bundle must differ")
    return digest


def _prerequisite(plan, started):
    selection = plan["selection"]
    if selection is None:
        return "selection_unverified"
    _fields(selection, {"merged_at_utc", "review_sha256"})
    if not _digest(selection["review_sha256"]) or _utc(selection["merged_at_utc"]) >= started:
        raise ValueError("verified selection must be merged before comparison")
    if plan["base_review_sha256"] is None:
        return "base_unverified"
    if not _digest(plan["base_review_sha256"]):
        raise ValueError("invalid base model review digest")
    return None


def _responses(plan, run):
    models = {}
    for side, adapter in (("base", None), ("candidate", plan["candidate_adapter_sha256"])):
        row = run[side]
        _fields(row, {"context", "adapter_sha256", "responses"})
        if row["context"] != plan["context"] or row["adapter_sha256"] != adapter:
            raise ValueError("changed questions, settings or adapter")
        models[side] = row["responses"]
    # Keep each message.content string untouched for the shared validator.
    return json.dumps({"questions": plan["questions"], "models": models}, ensure_ascii=False)


def _fraction(metric):
    return Fraction(metric["numerator"], metric["denominator"])


def _gain(models):
    return _fraction(models["candidate"]["group_accuracy"]) - _fraction(models["base"]["group_accuracy"])


def _metric_decision(models, margin):
    if margin is None:
        return "hold", "unapproved_margin"
    if any(side["failures"] for side in models.values()):
        return "hold", "invalid_responses"
    if any(not side["group_accuracy"]["denominator"] for side in models.values()):
        return "hold", "accuracy_undefined"
    if any(not side["precision"]["denominator"] for side in models.values()):
        return "hold", "precision_undefined"
    base, candidate = models["base"], models["candidate"]
    if _gain(models) < margin:
        return "keep", "insufficient_gain"
    if _fraction(candidate["precision"]) < _fraction(base["precision"]):
        return "keep", "precision_drop"
    return "eligible_for_review", "both_conditions"


def _recorded_probe(checks, stage, questions):
    row = checks.get(stage)
    return (isinstance(row, dict)
            and row.keys() == {"stage", "bundle_sha256", "questions_sha256", "response_sha256", "passed"}
            and row["stage"] == stage and isinstance(row["passed"], bool)
            and _digest(row["bundle_sha256"]) and row["questions_sha256"] == questions
            and _digest(row["response_sha256"]))


def _probe_passed(checks, stage, bundle, questions):
    return (_recorded_probe(checks, stage, questions)
            and checks[stage]["passed"] and checks[stage]["bundle_sha256"] == bundle)


def _switch_check(report, plan, probes_raw):
    eligible = report["decision"] == "eligible_for_review"
    if probes_raw is None:
        return "await_precheck" if eligible else "blocked"
    checks = _parse(probes_raw)
    phases = ("before", "after", "restored")
    if not isinstance(checks, dict) or checks.get("phase") not in phases:
        raise ValueError("expected a switch inspection phase")
    phase = checks["phase"]
    if checks.keys() - {"phase", "run_sha256", "previous_worker_sha256", *phases[:phases.index(phase) + 1]}:
        raise ValueError("unexpected switch evidence")
    prior, candidate = plan["previous_bundle_sha256"], report["candidate_bundle_sha256"]
    questions = plan["probe_questions_sha256"]
    linked = checks.get("run_sha256") == report["run_sha256"] and checks.get("previous_worker_sha256") == prior
    before = linked and eligible and _probe_passed(checks, "before", candidate, questions)
    if phase == "before":
        return "precheck_passed" if before else "blocked"
    after = before and _probe_passed(checks, "after", candidate, questions)
    if phase == "after":
        return "candidate_verified" if after else "rollback_required"
    # Only an explicit null documents a timeout. Malformed records cannot prove a failed attempt.
    observed = "after" in checks and (checks["after"] is None or _recorded_probe(checks, "after", questions))
    restored = (before and observed and not after
                and _probe_passed(checks, "restored", prior, questions))
    return "rollback_verified" if restored else "rollback_unverified"


def evaluate_adapter(contract: Interpretation, plan_raw: str, expected_plan_sha256: str,
                     run_raw: str, *, probes_raw=None) -> dict:
    """Use the independently pinned plan and one run. The result cannot publish or restore a version."""
    plan = _parse(plan_raw)
    if _sha(plan_raw) != expected_plan_sha256:
        raise ValueError("comparison plan changed")
    _validate_plan(contract, plan)
    run = _parse(run_raw)
    _fields(run, {"plan_sha256", "started_at_utc", "base", "candidate"})
    if run["plan_sha256"] != expected_plan_sha256:
        raise ValueError("comparison run refers to another plan")
    started = _utc(run["started_at_utc"])
    margin = _approved_margin(plan["approval"], started)
    pending = _prerequisite(plan, started)
    policy = plan["approval"] or {}
    report = dict(plan_sha256=expected_plan_sha256, run_sha256=_sha(run_raw),
                  candidate_bundle_sha256=_candidate_digest(plan),
                  previous_bundle_sha256=plan["previous_bundle_sha256"],
                  minimum_improvement=policy.get("minimum_improvement"),
                  improvement_unit=policy.get("improvement_unit"), accuracy_gain=None,
                  models=None, decision="hold", reason=pending)
    if not pending:
        inputs_sha256, answers = _selection_records(contract)
        if plan["context"]["questions_sha256"] != inputs_sha256:
            raise ValueError("different selection inputs")
        if plan["questions"] != answers:
            raise ValueError("different selection answers")
        report.update(score_categories(contract, _responses(plan, run)))
        report["selection_sha256"] = BANK_SHA256
        report["decision"], report["reason"] = _metric_decision(report["models"], margin)
        if all(row["group_accuracy"]["denominator"] for row in report["models"].values()):
            gain = _gain(report["models"])
            report["accuracy_gain"] = dict(numerator=gain.numerator, denominator=gain.denominator)
    report["switch_check"] = _switch_check(report, plan, probes_raw)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     epilog="See ml/llm/ADAPTER.md for inputs and decision states.")
    parser.add_argument("catalog", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("expected_plan_sha256")
    parser.add_argument("run", type=Path)
    parser.add_argument("--probes", type=Path)
    args = parser.parse_args()
    try:
        contract = Interpretation(catalog_path=args.catalog)
        report = evaluate_adapter(contract, args.plan.read_bytes().decode("utf-8"), args.expected_plan_sha256,
                                  args.run.read_bytes().decode("utf-8"),
                                  probes_raw=args.probes.read_bytes().decode("utf-8") if args.probes else None)
    except (OSError, UnicodeError, ImportError):
        parser.error("expected readable UTF-8 inputs and jsonschema with Draft202012Validator")
    except ValueError as exc:
        parser.error(str(exc))
    emit(report)


if __name__ == "__main__":
    main()
