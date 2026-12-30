"""Reconstruct replay-only request anchors and attach confirmed, time-safe product labels."""

from collections import defaultdict
from datetime import datetime, timezone
from typing import NamedTuple

from reco.core import session_close_at

from ml.retraining.recommendation_inputs import identifier, instant


class Event(NamedTuple):
    event_id: str
    ts: int
    order: int
    user: int
    product: int
    action: int
    session: str


def _text(row, key):
    value = row[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {key}")
    return value


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def _event(row, index, users):
    if str(row["user_id"]) not in users or row.get("fixture_only") or row.get("source", "replay") != "replay":
        raise ValueError("Expected a real shared-sample event")
    action = {"view": 0, "cart": 1, "purchase": 2}.get(row["event_type"])
    if action is None or type(row["source_row"]) is not int or row["source_row"] < 0:
        raise ValueError("Invalid action or source row")
    return Event(_text(row, "event_id"), instant(row["event_time_utc"]), index,
                 identifier(row["user_id"], "user_id"), identifier(row["product_id"], "product_id"),
                 action, _text(row, "session_id"))


def _ordered(rows, users, run):
    seen = set()
    previous = None
    for index, row in enumerate(rows):
        event = _event(row, index, users)
        key = event.ts, _text(row, "source_file"), row["source_row"]
        if previous is not None and previous >= key:
            raise ValueError("Expected event time and original source order")
        if event.event_id in seen or ("replay_run_id" in row and row["replay_run_id"] != run):
            raise ValueError("Duplicate event or mixed replay")
        previous = key
        seen.add(event.event_id)
        yield event


def _observe(event, known, purchases):
    known.add(event.product)
    if event.action == 2:
        purchases[event.user, event.product] = event.ts


def _history(rows, users, run, period):
    start, end = period
    seed_start = instant("2019-10-01T00:00:00Z")
    known, purchases, events = set(), {}, []
    for event in _ordered(rows, users, run):
        if not seed_start <= event.ts < end:
            raise ValueError("Event outside frozen history")
        if event.ts < start:
            _observe(event, known, purchases)
        else:
            events.append(event)
    if not known or not events:
        raise ValueError("Missing seed or observation history")
    return events, known, purchases


def _identity(row, run):
    if row["replay_run_id"] != run or row.get("fixture_only") or row.get("source", "replay") != "replay":
        raise ValueError("Wrong replay or non-replay evidence")
    return _text(row, "session_id"), identifier(row["user_id"], "user_id")


def _confirmed(row, seq, period):
    start, end = period
    first = instant(row["started_at_utc"])
    last = instant(row["last_event_at_utc"])
    if instant(row["complete_before_utc"]) != end or len(seq) != row["replay_event_count"] or last != seq[-1].ts:
        raise ValueError("Session coverage differs from observed events")
    status = row["label_status"]
    if status in ("excluded_late", "open_at_end"):
        return None
    if status != "confirmed" or row["has_late"] is not False:
        raise ValueError("Unexpected session status")
    final = instant(row["confirmed_at_utc"])
    if not session_close_at(last, 1800, "over") <= final < end:
        raise ValueError("Purchase truth precedes session close or exceeds the month")
    if row["purchased"] is not any(e.action == 2 for e in seq):
        raise ValueError("Unconfirmed or inconsistent purchase label")
    if first < start:
        return None
    if first != seq[0].ts or len(seq) != row["event_count"]:
        raise ValueError("Missing session history")
    return final


def _visits(events, rows, run, period):
    groups = defaultdict(list)
    for event in events:
        groups[event.session].append(event)
    closed, finals = {}, {}
    for row in rows:
        session, user = _identity(row, run)
        seq = groups.pop(session, None)
        if not seq or any(e.user != user for e in seq):
            raise ValueError("Unknown, duplicate or mixed-user session")
        final = _confirmed(row, seq, period)
        if final is not None:
            closed[session] = seq
            finals[session] = final
    if groups:
        raise ValueError("Missing replay session labels")
    return closed, finals


def _check_purchases(events, rows, run):
    expected = {e.event_id: (e.session, e.user, e.ts) for e in events if e.action == 2}
    for row in rows:
        source = (*_identity(row, run), instant(row["purchase_at_utc"]))
        if expected.pop(_text(row, "event_id"), None) != source:
            raise ValueError("Unmatched or duplicate purchase")
    if expected:
        raise ValueError("Missing purchase evidence")


def _plan(events, closed, period):
    from reco.pipeline import query_plan

    start, end = map(_iso, period)
    config = dict(session_gap_seconds=1800, session_gap_boundary="over", seed=20261116,
                  queries_per_session=3, query_min_interval_seconds=60,
                  rank_train=[start, end], validation=[end, end], test=[end, end], future=[end, end],
                  query_limits=dict(rank_train=None, validation=0, test=0, future=0))
    plan, _ = query_plan(events, closed, config)
    return plan


def _eligible(anchor, session, known, purchases, days):
    products = {e.product for e in session if e.order > anchor.order and e.action == 2}
    if anchor.action == 0:
        products.discard(anchor.product)
    limit = anchor.ts - days * 86400
    return sorted(str(item) for item in products if item in known and purchases.get((anchor.user, item), 0) <= limit)


def requests(inputs, users, period, relation):
    """Read normalized October + November events in the exact order used by the worker."""
    spec = inputs.spec
    run = spec["replay_run_id"]
    events, known, purchases = _history(inputs.records(spec["events"]), users, run, period)
    closed, finals = _visits(events, inputs.records(spec["sessions"]), run, period)
    _check_purchases(events, inputs.records(spec["purchases"]), run)
    plan = _plan(events, closed, period)
    ready = instant(spec["relation_ready_at_utc"])
    for e in events:
        _observe(e, known, purchases)
        if e.order not in plan:
            continue
        if e.ts <= ready:
            raise ValueError("Relation not available at request time")
        seq = closed[e.session]
        yield dict(request_id=e.event_id, event_id=e.event_id, user_id=str(e.user), session_id=e.session,
                   visible_event_count=e.order + 1, read_at_utc=_iso(e.ts),
                   last_raw_session_event_utc=_iso(seq[-1].ts), truth_final_at_utc=_iso(finals[e.session]),
                   eligible_purchase_ids=_eligible(e, seq, known, purchases, spec["purchase_exclusion_days"]),
                   replay_run_id=run, retriever_version=relation, browser_purchase_ids=[])
