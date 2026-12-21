"""Evaluate consecutive closed recommendation windows. No DAG or publication calls."""
from decimal import Decimal
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path

from ml.retraining.distribution_report import read_distribution_zip
from ml.retraining.steps import development_window, utc


SCOPE = ("replay_run_id", "rec_model_version", "retriever_version", "ranking_mode")
REPLAY_END = utc("2019-12-01T00:00:00Z")


def _scope_key(row):
    values = tuple(row.get(k) for k in SCOPE)
    for field, value in zip(SCOPE, values):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing or invalid {field}")
    return values


def _check_alignment(left, right, origin, width):
    if left < origin or (left - origin) % width or right - left != width:
        raise ValueError("Score windows must align with the report start and interval")


def _replay_window(start, end):
    if start < utc("2019-11-01T00:00:00Z"):
        raise ValueError("Performance windows must start in the November replay")
    return development_window(start, end)


def _fraction(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("Expected a finite metric in [0, 1]")
    return Decimal(str(value))


def decline_decision(windows, *, period_start_utc, baseline_ndcg, drop_fraction, period_seconds,
                     minimum_requests, consecutive):
    """Score closed windows aligned to the original report start, not the first observed row.

    Explicit parameters keep proposed thresholds out of deployment defaults.
    Distribution drift alone is never a trigger for a new training run.
    """
    baseline, drop = _fraction(baseline_ndcg), _fraction(drop_fraction)
    if (not baseline or not drop or type(consecutive) is not int or consecutive < 2
            or any(type(n) is not int or n <= 0 for n in (period_seconds, minimum_requests))):
        raise ValueError("Provide a positive baseline, drop and window settings")
    if not isinstance(period_start_utc, str):
        raise ValueError("Expected the report start as a UTC timestamp")
    origin, _ = _replay_window(utc(period_start_utc), REPLAY_END)
    width = timedelta(seconds=period_seconds)
    limit = baseline * (1 - drop)
    identity, end, streak, reason = None, None, 0, "no_windows"
    for row in windows:
        key = _scope_key(row)
        if identity not in (None, key):
            raise ValueError("Cannot mix replay, model, retriever or ranking mode")
        identity = key
        start, stop = _replay_window(utc(row["start_utc"]), utc(row["end_utc"]))
        _check_alignment(start, stop, origin, width)
        if end is not None and start < end:
            raise ValueError("Expected ordered, non-overlapping windows of the requested length")
        if start != end:
            streak = 0
        end = stop
        n = row["valid_purchase_requests"]
        if type(n) is not int or n < 0:
            raise ValueError("Invalid purchase request count")
        if n < minimum_requests:
            streak, reason = 0, "insufficient_requests"
        elif _fraction(row["ndcg_at_10"]) <= limit:
            streak += 1
            reason = "sustained_drop" if streak >= consecutive else "await_next_window"
        else:
            streak, reason = 0, "within_range"
    return {"trigger": streak >= consecutive, "reason": reason, "streak": streak,
            "ndcg_limit": float(limit), "end_utc": end.isoformat() if end else None}


def _verified_bytes(ref):
    if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
        raise ValueError("Expected a report path and SHA-256")
    data = Path(ref["path"]).read_bytes()
    if not ref["path"] or sha256(data).hexdigest() != ref["sha256"]:
        raise ValueError("Performance or distribution report checksum differs")
    return data


def verified_report(ref):
    result = json.loads(_verified_bytes(ref))
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON report")
    return result


def review_distribution(ref, *, replay_run_id, start_utc, cutoff_utc):
    """Validate a diagnostic independently, without assuming any recommendation scores."""
    raw = _verified_bytes(ref)
    data = read_distribution_zip(raw) if raw.startswith(b"PK") else json.loads(raw)
    if (not isinstance(replay_run_id, str) or not replay_run_id.strip() or not isinstance(data, dict)
            or data.get("replay_run_id") != replay_run_id or not data.get("metrics")):
        raise ValueError("Missing distribution metrics or mismatched distribution replay")
    left, right = _replay_window(*map(utc, data["period_utc"]))
    if not utc(start_utc) <= left < right <= utc(cutoff_utc):
        raise ValueError("Mismatched distribution interval")
    return {"sha256": ref["sha256"], "period_utc": data["period_utc"], "metrics": data["metrics"]}


def review_performance(performance, *, scope, cutoff_utc, policy, distribution=None):
    """Read the pinned report and consider only closed windows known by this replay cutoff."""
    if set(scope) != set(SCOPE):
        raise ValueError("Expected a pinned replay, model, retriever and ranking mode")
    selected = _scope_key(scope)
    cutoff = utc(cutoff_utc)
    report = verified_report(performance)
    start, end = _replay_window(*map(utc, report["period_utc"]))
    if (report["replay_run_id"] != scope["replay_run_id"] or not start < cutoff <= end
            or type(policy["consecutive"]) is not int or policy["consecutive"] < 2):
        raise ValueError("Invalid performance replay, cutoff or consecutive-window policy")
    diagnostic = None
    if distribution is not None:
        diagnostic = review_distribution(distribution, replay_run_id=scope["replay_run_id"],
                                         start_utc=report["period_utc"][0], cutoff_utc=cutoff_utc)
    seconds = policy["period_seconds"]
    if type(seconds) is not int or seconds <= 0:
        raise ValueError("Expected a positive performance interval in seconds")
    width = timedelta(seconds=seconds)
    windows, last_end = [], None
    for row in report["recommendation"]["windows"]:
        key = _scope_key(row)
        if row["replay_run_id"] != scope["replay_run_id"]:
            raise ValueError("Mixed replays in performance report")
        if key != selected:
            continue
        left, right, ready = map(utc, (row["start_utc"], row["end_utc"], row["available_at_utc"]))
        if (not start <= left < right <= end or ready < right
                or (last_end is not None and left < last_end)):
            raise ValueError("Invalid score window or availability")
        _check_alignment(left, right, start, width)
        last_end = right
        if right > cutoff:
            continue
        counts = ("valid_purchase_requests", "pending", "boundary", "excluded", "without_purchase")
        if (any(type(row.get(k)) is not int or row[k] < 0 for k in (*counts, "normal_requests"))
                or sum(row[k] for k in counts) != row["normal_requests"]):
            raise ValueError("Inconsistent window denominator")
        if ready > cutoff:
            # The aggregate must not use a label that is not available at this cutoff.
            continue
        windows.append(row)
    decision = decline_decision(windows, period_start_utc=report["period_utc"][0], **policy)
    if windows and cutoff - utc(windows[-1]["end_utc"]) >= width:
        decision.update(trigger=False, reason="missing_latest_window", streak=0)
    return {**decision, **scope, "cutoff_utc": cutoff_utc, "performance_sha256": performance["sha256"],
            "distribution": diagnostic, "policy": dict(policy), "eligible_windows": len(windows)}
