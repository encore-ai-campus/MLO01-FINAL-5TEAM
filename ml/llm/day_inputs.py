"""Validate and freeze the same evidence for preflight and publication."""
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace

from .daily_reasons import Day
from .day_guard import digest
from .home_chat import ChatPlan, _check_prompt
from .home_reasons import DailySources, _prompts
from .replay_input import from_day_close


@dataclass(frozen=True)
class CheckedDay:
    day: Day
    rows: tuple
    sources: DailySources
    report: dict


def _snapshot(sources, stats, prices):
    def behavior(day, pid):
        if pid not in stats:
            row = sources.behavior(day, pid)
            if not isinstance(row, Mapping):
                raise ValueError("Missing product snapshot")
            stats[pid] = deepcopy(dict(row))
        return stats[pid]

    def limit(day, key):
        if key not in prices:
            prices[key] = sources.category_limit(day, key)
        return prices[key]

    return replace(sources, behavior=behavior if callable(sources.behavior) else None,
                   category_limit=limit if callable(sources.category_limit) else None)


def _items(rows):
    if rows is None or isinstance(rows, (dict, str, bytes)):
        raise ValueError("Expected product evidence")
    items = []
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 2 or not all(isinstance(v, str) for v in row):
            raise ValueError("Expected reason and raw product JSON")
        items.append(tuple(row))
    if not items:
        raise ValueError("No product evidence")
    return tuple(items)


def _proof(sources, stats, prices):
    # Only hash consumed snapshot fields. Unrelated warehouse fields can have arbitrary types.
    fields = ("product_id", "source_version", "cutoff_utc", "replay_run_id", "co_purchases",
              "converted_sessions", "viewed_sessions", "view_to_purchase", "price_change")
    snapshots = {pid: {k: row.get(k) for k in fields} for pid, row in stats.items()}
    limits = {key: (str(value.maximum), value.inclusive) for key, value in prices.items()}
    return dict(brand=sources.brand_label, minimum=str(sources.minimum_ratio), limits=limits, snapshots=snapshots)


def check_day(source, rows, plan, sources):
    from libs.llm.reason_check import REASONS

    if not isinstance(plan, ChatPlan) or not isinstance(sources, DailySources):
        raise ValueError("Expected generation plan and evidence sources")
    record = from_day_close(source.receipt, source.summary, source.summary_sha256, expected_run=source.expected_run)
    day = Day.from_summary(record.replay_run_id, plan.version, record.summary,
                           boundary_time_utc=record.cutoff.isoformat())
    items = _items(rows)
    stats, prices = {}, {}
    frozen = _snapshot(sources, stats, prices)
    kinds, products = Counter(), set()
    for product, prompt in _prompts(day, items, REASONS, frozen):
        _check_prompt(prompt)
        products.add(product)
        kinds[prompt.kind] += 1
    fingerprint = digest([day.replay_run_id, day.generation_version, source.summary_sha256,
                          source.receipt["boundary_id"], source.receipt["completion_sha256"],
                          items, _proof(sources, stats, prices)])
    report = dict(replay_run_id=day.replay_run_id, cutoff_utc=day.cutoff_utc.isoformat(),
                  source_version=day.source_version, generation_version=day.generation_version,
                  summary_sha256=source.summary_sha256, input_sha256=fingerprint,
                  products=len(products), kinds=dict(kinds))
    return CheckedDay(day, items, frozen, report)
