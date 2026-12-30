"""ML tasks called by the shared Airflow DAG, with externally supplied data and publishing adapters."""

import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path


def load_targets(path=None):
    path = Path(path) if path is not None else Path(__file__).with_name("targets.json")
    return json.loads(path.read_text(encoding="utf-8"))


def utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("Expected an explicit UTC instant")
    return parsed.astimezone(timezone.utc)


def development_window(start, end):
    """Reserve December 2019 and later for final evaluation, never model selection."""
    if not start < end or end > utc("2019-12-01T00:00:00Z"):
        raise ValueError("The reserved December final evaluation cannot be used for training or selection")
    return start, end


def training_commit(context):
    requested = context.get("code_version")
    image = os.environ.get("ML_TRAINING_GIT_COMMIT")
    if image is not None and requested is not None and requested != image:
        raise ValueError("Requested code_version differs from the worker image Git commit")
    value = image if requested is None else requested
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError("code_version must be the full training Git commit")
    return value


def delta_versions(record, *, source="Training input"):
    tables = record.get("delta_versions")
    if not isinstance(tables, dict) or not tables or any(
        not isinstance(name, str) or not name.strip() or type(version) is not int or version < 0
        for name, version in tables.items()
    ):
        raise ValueError(f"{source} must provide delta_versions mapping Delta table names to nonnegative integers")
    return tables


def validate_quality_audit(audit, run_id, snapshot_id):
    if not isinstance(audit, dict) or audit.get("snapshot_id") != snapshot_id or audit.get("run_id") != run_id:
        raise ValueError("Quality audit belongs to a different run or snapshot")
    if (audit.get("status") != "pass" or audit.get("downstream_allowed") is not True
            or type(audit.get("evaluated_checks")) is not int or audit["evaluated_checks"] < 1
            or type(audit.get("passed_checks")) is not int or audit["passed_checks"] != audit["evaluated_checks"]
            or type(audit.get("failed_checks")) is not int or audit["failed_checks"] != 0):
        raise ValueError("Quality audit missing, failed or incomplete")


def run_inputs(request, audit, targets):
    """Pin the replay cutoff and the evaluated Delta snapshot for all downstream tasks."""
    if not isinstance(request.get("run_id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", request["run_id"]):
        raise ValueError("run_id must contain only ASCII letters, digits, underscores or hyphens")
    if (not request.get("snapshot_id") or not request.get("current_version")
            or request["model"] not in {"rec_model", "conversion_model"}):
        raise ValueError("Missing run, snapshot or model")
    cutoff = utc(request["cutoff_utc"])
    development_window(utc("2019-01-01T00:00:00Z"), cutoff)
    validate_quality_audit(audit, request["run_id"], request["snapshot_id"])
    if request.get("input_format") is not None:
        from ml.retraining.parquet_quality import gate_audit
        checked = gate_audit(request)
        if any(audit.get(key) != value for key, value in checked.items()):
            raise ValueError("Quality audit differs from the verified official Parquet receipt")
    elif delta_versions(audit, source="Quality audit") != delta_versions(request, source="Training request"):
        raise ValueError("Quality audit Delta tables or versions differ from the training request")
    if targets["T-RET-06"]["max_active_runs"] != 1:
        raise ValueError("Only one shared run may be active")
    mode = request["mode"]
    if mode not in ("normal", "demo"):
        raise ValueError("Unknown replay mode")
    hours = targets["T-RET-07"][mode + "_replay_hours"]
    if type(hours) is not int or hours <= 0:
        raise ValueError("Invalid replay interval")
    last = request.get("previous_cutoff_utc")
    if last is not None:
        elapsed = cutoff - utc(last)
        if elapsed <= timedelta(0):
            raise ValueError("Duplicate or older replay cutoff")
        if elapsed < timedelta(hours=hours):
            raise ValueError("Scheduled replay cutoff is not due")
    if request.get("trigger", "scheduled") != "scheduled":
        from ml.retraining.performance_start import TRIGGER, performance_gate
        if request["trigger"] != TRIGGER:
            raise ValueError("Unknown replay trigger")
        if not performance_gate(request, targets)["trigger"]:
            raise ValueError("Performance criteria were not met")
    elif "performance_input" in request:
        raise ValueError("A performance report requires the explicit performance trigger")
    if request["model"] == "rec_model":
        from ml.retraining.evaluation_provenance import input_commit
        request = {**request, "code_version": input_commit(request)}
        if request.get("evaluation_mode", "replay") != "replay":
            recommendation_window({**request, "targets": targets}, request["evaluation_period_utc"])
    context = {**request, "targets": targets}
    if "frozen_input" in context:
        from ml.retraining.frozen_input import source_context
        source_context(context)
    return context


def replay_identity(context, evidence):
    """Use a replay identity only when both the request and frozen input supply it."""
    if "replay_run_id" not in context and "replay_run_id" not in evidence:
        return None
    from ml.retraining.replay_sources import development
    replay = context.get("replay_run_id")
    if (not isinstance(replay, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", replay)
            or evidence.get("replay_run_id") != development(context)):
        raise ValueError("Matching replay_run_id required in the request and training input")
    return replay


def validate_training_input(context, evidence):
    """Check the actual training selection before fitting; validation data is a separate selection."""
    if context.get("input_format") is not None:
        from ml.retraining.parquet_quality import gate_audit
        gate_audit(context)
        if (evidence.get("source_files") != context["source_files"]
                or evidence.get("quality_receipt") != context["quality_receipt"]
                or evidence.get("delta_versions") not in (None, {})):
            raise ValueError("Training input differs from the checked official Parquet source")
        different_source = False
    else:
        different_source = delta_versions(evidence) != context["delta_versions"]
    if (different_source
            or evidence.get("snapshot_id") != context["snapshot_id"]
            or not context.get("sample_version") or evidence.get("sample_version") != context["sample_version"]
            or type(evidence.get("sample_bps")) is not int or evidence["sample_bps"] != 200):
        raise ValueError("Training input differs from the frozen 2% snapshot")
    replay_identity(context, evidence)
    if context.get("evaluation_mode") == "fixed_official":
        fixed = context.get("fixed_input_sha256")
        if (context.get("model") != "rec_model" or context.get("mode") != "demo"
                or not isinstance(fixed, str) or not re.fullmatch(r"[0-9a-f]{64}", fixed)
                or evidence.get("relation_data_version") != fixed):
            raise ValueError("Fixed recommendation input differs from the pinned official manifest")
    from ml.retraining.frozen_input import verify_selection
    verify_selection(context, evidence)
    cutoff = utc(context["cutoff_utc"])
    development_window(utc("2019-01-01T00:00:00Z"), cutoff)
    if utc(evidence["last_training_event_utc"]) >= cutoff:
        raise ValueError("Training event at or after cutoff")
    if context["model"] == "conversion_model" and utc(evidence["last_label_confirmed_at_utc"]) >= cutoff:
        raise ValueError("Purchase label at or after cutoff")
    return evidence


def monthly_recommendation_period(cutoff):
    """Delay six hours and hold out 18 hours only for the three month-end cutoffs."""
    first = utc("2019-11-27T00:00:00Z")
    if cutoff - first in (timedelta(0), timedelta(hours=6), timedelta(hours=12)):
        start = cutoff + timedelta(hours=6)
        return start, start + timedelta(hours=18)
    return None


def _check_demo_period(context, start, end):
    policy = context["targets"] if "targets" in context else load_targets()
    hours = policy["T-RET-07"]["demo_replay_hours"]
    expected = monthly_recommendation_period(utc(context["cutoff_utc"]))
    if expected and context.get("trigger", "scheduled") == "scheduled":
        if type(hours) is not int or hours != 6 or (start, end) != expected:
            raise ValueError("Expected exactly one demo replay cycle delay and an 18-hour recommendation window")
    elif type(hours) is not int or hours <= 0 or end - start != timedelta(hours=hours):
        raise ValueError("Expected exactly one demo replay cycle ending at the evaluation boundary")


def recommendation_window(context, period):
    """Validate the held-out window; the provider supplies its decision boundary."""
    start, end = development_window(*map(utc, period))
    if not utc(context["cutoff_utc"]) <= start < end:
        raise ValueError("Evaluation window overlaps fitted data or is empty")
    evaluation_mode = context.get("evaluation_mode", "replay")
    if evaluation_mode not in ("replay", "fixed_official"):
        raise ValueError("Unknown recommendation evaluation mode")
    if evaluation_mode == "fixed_official":
        pinned = context.get("evaluation_period_utc")
        checksum = context.get("fixed_input_sha256")
        if (context.get("model") != "rec_model" or context["mode"] != "demo"
                or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
                or not isinstance(pinned, list) or len(pinned) != 2
                or tuple(map(utc, pinned)) != (start, end)):
            raise ValueError("Fixed official evaluation must match the pinned demo period and input manifest")
        return start, end
    if context["mode"] == "demo":
        _check_demo_period(context, start, end)
    return start, end


def number(value, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError("Invalid threshold or evaluation metric")
    return value


def population_digest(ranked_path):
    """Hash the request, user and purchase truth, preserving evaluation order for all three arms."""
    digest = sha256()
    with Path(ranked_path).open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                row = json.loads(line)
                truth = sorted(row["eligible_purchase_ids"], key=lambda value: (type(value).__name__, value))
                key = [row["request_id"], row["user"], truth]
                digest.update(json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    return digest.hexdigest()


def recommendation_decision(report, targets):
    """Read paired comparison.py outputs for relation, ranking and actual serving-bundle comparisons."""
    comparisons = {
        "relation": ("candidate_recall", "recall", "ndcg"),
        "ranking": ("recall", "ndcg"),
        "bundle": ("candidate_recall", "recall", "ndcg"),
    }
    minimum = targets["T-RET-02"]["rec_purchase_requests"]
    if type(minimum) is not int or minimum < 1:
        raise ValueError("Invalid minimum evaluation size")
    values = {}
    arm_files = {}
    denominators = set()
    user_counts = set()
    cohorts = {report[arm]["population_sha256"] for arm in comparisons}
    if (len(cohorts) != 1 or any(not isinstance(h, str) or len(h) != 64
                                 or any(c not in "0123456789abcdef" for c in h) for h in cohorts)):
        raise ValueError("Different or missing request/user/truth populations")
    for arm, metrics in comparisons.items():
        files = set()
        for metric in metrics:
            score = report[arm][metric]
            paired = score["comparison"]
            if (score["metric"] != metric or score["input_format"] != "ranked"
                    or score["bootstrap"]["unit"] != "user" or paired["unit"] != "user"):
                raise ValueError("Expected paired user-resampled ranked requests")
            files.add((score["baseline_sha256"], score["candidate_sha256"]))
            count, labeled = score["requests"], score["requests_with_truth"]
            if type(count) is not int or type(labeled) is not int or not 0 <= labeled <= count:
                raise ValueError("Invalid evaluation counts")
            denominators.add((count, labeled))
            if type(paired["users"]) is not int or not 0 <= paired["users"] <= labeled:
                raise ValueError("Invalid bootstrap user count")
            user_counts.add(paired["users"])
            if paired["users"] < 2:
                if paired["mean_delta"] is not None or paired["ci95"] != [None, None]:
                    raise ValueError("Insufficient users for a paired interval")
                continue
            low, high = paired["ci95"]
            number(low, -1, 1)
            number(high, low, 1)
            values[arm, metric] = number(paired["mean_delta"], -1, 1), low
        if len(files) != 1:
            raise ValueError("Metrics in one comparison must use the same ranked files")
        arm_files[arm] = next(iter(files))
    if (arm_files["relation"][1] != arm_files["ranking"][0]
            or arm_files["ranking"][1] != arm_files["bundle"][1]):
        raise ValueError("Recommendation comparisons refer to different candidate files")
    if len(denominators) != 1 or len(user_counts) != 1:
        raise ValueError("Comparison populations differ")
    if next(iter(denominators))[1] < minimum or next(iter(user_counts)) < 2:
        return "defer"
    if any(values["relation", k][0] < -number(targets["T-RET-03"]["maximum_drop"], 0, 1)
           for k in comparisons["relation"]):
        return "keep"
    ranking = targets["T-RET-05"]
    if (values["ranking", "ndcg"][1] <= number(ranking["ndcg_ci_floor_exclusive"], 0, 1)
            or values["ranking", "recall"][0] < -number(ranking["maximum_recall_drop"], 0, 1)):
        return "keep"
    policy = targets["T-RET-08"]
    if values["bundle", "ndcg"][1] <= number(policy["ndcg_ci_floor_exclusive"], 0, 1):
        return "keep"
    if policy["minimum_ndcg_gain"] is None or policy["maximum_auxiliary_drop"] is None:
        return "defer"
    if (values["bundle", "ndcg"][0] < number(policy["minimum_ndcg_gain"], 0, 1)
            or any(values["bundle", k][0] < -number(policy["maximum_auxiliary_drop"], 0, 1)
                   for k in ("recall", "candidate_recall"))):
        return "keep"
    return "candidate"


def conversion_window(cutoff_utc, period):
    if not isinstance(period, (list, tuple)) or len(period) != 2:
        raise ValueError("Expected a pinned purchase evaluation period")
    start, end = development_window(*map(utc, period))
    if not utc(cutoff_utc) <= start < end:
        raise ValueError("Purchase evaluation overlaps training or is empty")
    return start, end


def conversion_run_decision(report, targets, *, cutoff_utc, evaluation_period, model_versions):
    """Bind the scored artifacts and period to the run before applying the metric policy."""
    start, end = conversion_window(cutoff_utc, evaluation_period)
    if tuple(map(utc, report["period_utc"])) != (start, end):
        raise ValueError("Purchase report differs from the pinned evaluation period")
    if report["decision"]["model_versions"] != model_versions:
        raise ValueError("Purchase scores refer to different model versions")
    return conversion_decision(report, targets)


def conversion_decision(report, targets):
    """Evaluate the session-weighted metric policy, also used by offline control tests."""
    from ml.conversion_model.evaluation.candidate_decision import candidate_window_issue, decision_record

    record = report["decision"]
    if report["weighting"] != "equal_per_visit" or record["evaluation_period_utc"] != report["period_utc"]:
        raise ValueError("Expected session-weighted evaluation over one fixed period")
    group = report["evaluation"]["all"]
    minimum = targets["T-RET-02"]["conversion_sessions_per_label"]
    if type(minimum) is not int or minimum < 1:
        raise ValueError("Invalid purchase session minimum")
    if (min(group["purchase_visits"], group["nonpurchase_visits"]) < minimum
            or candidate_window_issue(report["period_utc"], record["evaluation_days_with_data"])):
        return "defer"
    checked = decision_record(
        group, record["candidate_minus_current_intervals"], current_key="current", candidate_key="candidate",
        model_versions=record["model_versions"], evaluation_period_utc=report["period_utc"],
        thresholds=targets["T-RET-04"], minimum_visits_per_label=minimum,
    )
    if record.get("thresholds") != targets["T-RET-04"] or checked["status"] != record["status"]:
        raise ValueError("Evaluation does not match the frozen purchase policy")
    if checked["status"] == "eligible_for_team_validation":
        return "candidate"
    return "defer" if checked["status"] in {"insufficient_data", "keep_current_uncertainty"} else "keep"
