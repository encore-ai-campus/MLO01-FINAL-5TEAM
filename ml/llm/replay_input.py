"""Read one completed replay boundary and independently confirmed behavior summary."""
from datetime import timedelta
from hashlib import sha256
import re

from .daily_bridge import PublishedDay
from .daily_reasons import _boundary, _text
from .generation import _parse


def _completed(receipt, expected_run):
    if not isinstance(receipt, dict) or receipt.get("replay_run_id") != expected_run:
        raise ValueError("Unexpected replay")
    required = dict(status="resumed", quality="pass", interest="success", fallback="success")
    if any(receipt.get(key) != value for key, value in required.items()):
        raise ValueError("Day has not completed publication")
    for key in ("job", "quality_key", "completion_sha256"):
        _text(receipt.get(key))
    if not re.fullmatch(r"[0-9a-f]{64}", receipt["completion_sha256"]):
        raise ValueError("Missing completion evidence")
    for key, low in (("delta_version", 0), ("attempt", 1), ("retries", 0)):
        if type(receipt.get(key)) is not int or receipt[key] < low:
            raise ValueError("Invalid day-close counters")


def from_day_close(receipt, summary_bytes, summary_sha256, *, expected_run):
    """Use the run_daily result. The caller independently confirms the data08 publication."""
    from reco.replay_resume import boundary_context

    _completed(receipt, expected_run)
    stamp = receipt.get("boundary_time_utc")
    context = boundary_context(expected_run, stamp, receipt.get("behavior_topic"),
                               receipt.get("behavior_end_offsets"))
    if receipt.get("boundary_id") != context["boundary_id"]:
        raise ValueError("Changed day boundary")
    cutoff = _boundary(stamp)
    if receipt.get("day") != (cutoff - timedelta(days=1)).date().isoformat():
        raise ValueError("Day is not the previous UTC date")
    if not isinstance(summary_bytes, bytes) or sha256(summary_bytes).hexdigest() != summary_sha256:
        raise ValueError("Unexpected behavior summary")
    raw = summary_bytes.decode("utf-8")
    info = _parse(raw)
    if not isinstance(info, dict) or _boundary(info.get("cutoff_utc")) != cutoff:
        raise ValueError("Behavior publication has another cutoff")
    if info.get("replay_run_id", expected_run) != expected_run:
        raise ValueError("Behavior publication has another replay")
    _text(info.get("version"))
    return PublishedDay(expected_run, cutoff, raw)
