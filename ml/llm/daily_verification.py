"""Compare captured daily results and home observations without serving a response."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
import re
from typing import Iterable

from .daily_reasons import DailyResult, Sentence, _text, _utc


@dataclass(frozen=True, slots=True)
class HomeRead:
    replay_run_id: str
    product_id: str
    kind: str
    replay_at: datetime
    observed_at: datetime

    def __post_init__(self):
        for value in (self.replay_run_id, self.product_id, self.kind):
            _text(value)
        if not re.fullmatch(r"[1-9][0-9]{0,18}", self.product_id) or int(self.product_id) >= 2**63:
            raise ValueError("Invalid observed product ID")
        _utc(self.replay_at)
        _utc(self.observed_at)


def verify_saved(batch: DailyResult, saved: Iterable[Sentence]) -> None:
    """Compare one complete readback, including multiplicity and unfilled templates."""
    if Counter(batch.approved) != Counter(saved):
        raise ValueError("Stored sentences differ from the approved batch")


def verify_selection(receipts: Iterable[tuple[Sentence, datetime]], read: HomeRead,
                     selected: Sentence | None) -> None:
    """Compare wall-clock read receipts, including publication at observation time."""
    _verify_selection(receipts, read, selected, replay_clock=False)


def verify_replay_selection(receipts: Iterable[tuple[Sentence, datetime]], read: HomeRead,
                            selected: Sentence | None) -> None:
    """Compare replay available_at values, strictly before the request's replay clock."""
    _verify_selection(receipts, read, selected, replay_clock=True)


def _verify_selection(receipts, read, selected, *, replay_clock):
    eligible = {}
    key = read.replay_run_id, read.product_id, read.kind
    for row, published_at in receipts:
        _utc(published_at)
        if (row.day.replay_run_id, row.product_id, row.kind) != key:
            continue
        cutoff = row.day.cutoff_utc
        if cutoff >= read.replay_at:
            continue
        if replay_clock:
            if not cutoff <= published_at < read.replay_at:
                continue
        elif published_at > read.observed_at:
            continue
        if cutoff in eligible:
            raise ValueError("Ambiguous release at one cutoff")
        eligible[cutoff] = row
    expected = eligible[max(eligible)] if eligible else None
    if selected != expected:
        raise ValueError("Observed template differs from the latest usable release")


def home_display(visits, elapsed_ms, *, timeouts, hidden, previous_only):
    """Audit an already matched cohort of visits started during a batch."""
    counts = (visits, timeouts, hidden, previous_only)
    if any(type(n) is not int or n < 0 for n in counts) or not visits:
        raise ValueError("Expected positive visit count and nonnegative failure counts")
    times = list(elapsed_ms)
    failed = timeouts + hidden + previous_only
    if len(times) + failed != visits:
        raise ValueError("Incomplete or duplicated visit counts")
    if any(type(t) not in (int, float) or not isfinite(t) or t < 0 for t in times):
        raise ValueError("Invalid home display duration")
    rank = visits - visits // 20
    over = failed + sum(t > 2500 for t in times)
    within = visits - over >= rank
    # Failures exceed the target but have no exact duration.
    p95 = sorted(times)[rank - 1] if within or not failed else None
    return dict(visits=visits, timeouts=timeouts, hidden=hidden, previous_only=previous_only,
                over_2500_ms=over, p95_ms=p95, within_target=within)
