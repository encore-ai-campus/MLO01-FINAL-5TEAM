"""Match the independent batch visit ledger to screen outcomes before computing p95."""
import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path

from .__main__ import emit
from .daily_reasons import _text, _utc
from .daily_verification import home_display
from .generation import _parse


def _instant(raw):
    _text(raw)
    stamp = datetime.fromisoformat(raw)
    _utc(stamp)
    return stamp


def _index(rows, fields):
    result = {}
    if not isinstance(rows, list):
        raise ValueError("Expected a list of visits")
    for row in rows:
        if not isinstance(row, dict) or row.keys() != fields:
            raise ValueError("Invalid visit fields")
        key = row["visit_id"]
        _text(key)
        if key in result or key != key.strip():
            raise ValueError("Ambiguous visit ID")
        result[key] = row
    return result


def _window(batch, starts):
    if not isinstance(batch, dict) or batch.keys() != {"batch_id", "replay_run_id", "start", "end"}:
        raise ValueError("Missing batch identity or execution window")
    _text(batch["batch_id"])
    _text(batch["replay_run_id"])
    start, end = _instant(batch["start"]), _instant(batch["end"])
    if start >= end or any(not start <= _instant(row["started_at"]) < end for row in starts.values()):
        raise ValueError("Visit outside batch window")


def audit_visits(batch, visits, observations):
    """Audit one preselected batch. Never drop an unmatched visit or infer a timeout."""
    starts = _index(visits, {"visit_id", "started_at"})
    views = _index(observations, {"visit_id", "outcome", "elapsed_ms"})
    _window(batch, starts)
    if starts.keys() != views.keys():
        raise ValueError("Visit ledger and screen IDs differ")
    times, failures = [], Counter()
    for view in views.values():
        status, elapsed = view["outcome"], view["elapsed_ms"]
        if status == "shown":
            times.append(elapsed)
        elif status in ("timeout", "hidden", "previous_only") and elapsed is None:
            failures[status] += 1
        else:
            raise ValueError("Invalid display observation")
    metrics = home_display(len(starts), times, timeouts=failures["timeout"], hidden=failures["hidden"],
                           previous_only=failures["previous_only"])
    return {**batch, **metrics}


def audit_captures(batch, ledger, screens):
    """Reject stale files before matching visit identifiers."""
    if not isinstance(batch, dict):
        raise ValueError("Missing batch")
    for capture in (ledger, screens):
        if not isinstance(capture, dict) or capture.keys() != {"batch_id", "replay_run_id", "rows"}:
            raise ValueError("Invalid capture")
        if any(capture[k] != batch.get(k) for k in ("batch_id", "replay_run_id")):
            raise ValueError("Capture belongs to another batch")
    return audit_visits(batch, ledger["rows"], screens["rows"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("batch", "visits", "observations"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        rows = [_parse(p.read_bytes().decode("utf-8")) for p in (args.batch, args.visits, args.observations)]
        emit(audit_captures(*rows))
    except (OSError, ValueError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
