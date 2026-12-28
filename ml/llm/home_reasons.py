"""Bind the daily evidence to the shared home reason checker without personalizing the prompt."""
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import json
from typing import Callable

from .daily_reasons import Day, DailyResult, Sentence, _drop_numbers, _prepare, _text


@dataclass(frozen=True, slots=True)
class CategoryLimit:
    """A caller-confirmed, same-category comparison in the original price unit."""
    day: Day
    category_key: str
    maximum: Decimal
    inclusive: bool


@dataclass(frozen=True, slots=True)
class DailySources:
    """Only supply agreed inputs for the kinds requested on this day."""
    behavior: Callable[[Day, int], Mapping | None] | None = None
    minimum_ratio: Decimal | None = None
    brand_label: str | None = None
    category_limit: Callable[[Day, str], CategoryLimit | None] | None = None


@dataclass(frozen=True, slots=True)
class ReasonPrompt:
    kind: str
    claims: tuple[str, ...]
    extras: tuple[str, ...]
    numbers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HomeResult(DailyResult):
    rejection_counts: tuple[tuple[str, int], ...]

    def metrics(self):
        return DailyResult.metrics(self) | {"rejection_counts": dict(self.rejection_counts)}


def _one(facts, kind, label=None):
    values = [f["datum"] for f in facts if f["kind"] == kind and (label is None or f["label"] == label)]
    if len(values) != 1:
        raise ValueError("Missing or ambiguous evidence")
    return values[0]


def _snapshot(day, pid, behavior):
    if not callable(behavior):
        raise ValueError("A published behavior snapshot is required")
    row = behavior(day, pid)
    if (not isinstance(row, Mapping) or type(row.get("product_id")) is not int or row["product_id"] != pid
            or row.get("source_version") != day.source_version or not isinstance(row.get("cutoff_utc"), str)):
        raise ValueError("Missing or mismatched behavior snapshot")
    if row.get("replay_run_id", day.replay_run_id) != day.replay_run_id:
        raise ValueError("Wrong behavior replay")
    stamp = datetime.fromisoformat(row["cutoff_utc"])
    if stamp.utcoffset() != timedelta(0) or stamp != day.cutoff_utc:
        raise ValueError("Wrong behavior cutoff")
    return row


def _check_pairs(row):
    pairs = row.get("co_purchases")
    if not isinstance(pairs, (list, tuple)) or not pairs:
        raise ValueError("No observed co-purchase")
    seen = {row["product_id"]}
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Invalid co-purchase")
        peer, count = pair
        if (type(peer) is not int or not 0 < peer < 2**63 or peer in seen
                or type(count) is not int or count <= 0):
            raise ValueError("Invalid peer or session count")
        seen.add(peer)


def _ratio(row, minimum):
    if not isinstance(minimum, Decimal) or not minimum.is_finite() or not 0 <= minimum <= 1:
        raise ValueError("A confirmed minimum ratio is required")
    n, d = row.get("converted_sessions"), row.get("viewed_sessions")
    value = row.get("view_to_purchase")
    if (type(n) is not int or type(d) is not int or not 0 < n <= d
            or type(value) not in (float, int) or value != n / d or Fraction(n, d) < minimum):
        raise ValueError("Missing, inconsistent or ineligible conversion ratio")
    # No rounding policy: expose only exact whole percentages, never counts or approximations.
    percent, remainder = divmod(100*n, d)
    return () if remainder else (f"{percent}%",)


def _check_price(day, key, facts, category_limit):
    _text(key)
    price = _one(facts, "price")
    limit = category_limit(day, key) if callable(category_limit) else None
    if (not isinstance(limit, CategoryLimit) or limit.day != day or limit.category_key != key
            or not isinstance(limit.maximum, Decimal) or not limit.maximum.is_finite()
            or limit.maximum <= 0 or type(limit.inclusive) is not bool):
        raise ValueError("Missing or mismatched price comparison")
    value = Decimal(price["value"])
    if value != price["value_num"] or value > limit.maximum or (value == limit.maximum and not limit.inclusive):
        raise ValueError("Ineligible price")


def _numbers(item, sources, cache):
    product = json.loads(item.product_json, parse_float=Decimal)
    facts = product["facts"]
    if any(f["kind"] == "interest" for f in facts):
        raise ValueError("Personal interest is not a daily input")
    if item.kind == "viewed_brand":
        _text(sources.brand_label)
        brand = _one(facts, "attribute", sources.brand_label)
        if brand["type"] != "enum" or brand["unit"]:
            raise ValueError("Expected a brand attribute")
        _text(brand["value"])
    elif item.kind == "viewed_category":
        _text(product["category_key"])
    elif item.kind in ("co_purchase", "view_to_purchase", "price_drop"):
        return _behavior_numbers(item, sources, cache)
    elif item.kind == "low_price":
        _check_price(item.day, product["category_key"], facts, sources.category_limit)
    else:
        raise ValueError("Unsupported home reason")
    return ()


def _behavior_numbers(item, sources, cache):
    pid = int(item.product_id)
    if pid not in cache:
        cache[pid] = _snapshot(item.day, pid, sources.behavior)
    if item.kind == "co_purchase":
        _check_pairs(cache[pid])
        return ()
    if item.kind == "price_drop":
        return _verified_drop(item, cache[pid])
    return _ratio(cache[pid], sources.minimum_ratio)


def _verified_drop(item, row):
    numbers = _drop_numbers(item)
    data = json.loads(item.product_json, parse_float=Decimal)
    datum = _one(data["facts"], "price_change")
    change = row.get("price_change")
    # The behavior snapshot records an absolute delta, not a percentage.
    if (type(change) not in (float, int) or datum["unit"] == "%"
            or Decimal(str(change)) != datum["value_num"]):
        raise ValueError("Price change differs from the daily snapshot")
    return numbers


def _prompts(day, rows, reasons, sources):
    cache = {}
    for item in _prepare(day, rows):
        numbers = _numbers(item, sources, cache)
        claims, extras = reasons[item.kind]
        yield item.product_id, ReasonPrompt(item.kind, tuple(claims), tuple(extras), numbers)


def _rejection(prompt, text):
    from libs.llm.reason_check import check_reason_text

    if type(text) is not str:
        raise ValueError("Expected generated text")
    if text.strip():
        _text(text)
    reason = check_reason_text(prompt.kind, text, numbers=prompt.numbers)
    if reason is not None:
        _text(reason)
        return reason
    slot = {"viewed_brand": "{브랜드}", "viewed_category": "{카테고리}"}.get(prompt.kind)
    remainder = text.replace(slot, "", 1) if slot else text
    if "{" in remainder or "}" in remainder:
        return "invalid_slot"
    return None


def prepare_home_reasons(day: Day, rows, *, generate, sources: DailySources) -> HomeResult:
    """Prepare only preselected claims. A missing proof stops generation for the whole input."""
    from libs.llm.reason_check import REASONS

    if not isinstance(day, Day) or not callable(generate) or isinstance(rows, (dict, str, bytes)) or rows is None:
        raise ValueError("Expected a daily snapshot, product rows and a generator")
    if not isinstance(sources, DailySources):
        raise ValueError("Expected daily evidence sources")
    prompts = tuple(_prompts(day, rows, REASONS, sources))
    approved = []
    rejected = Counter()
    for pid, prompt in prompts:
        text = generate(prompt)
        rejection = _rejection(prompt, text)
        if rejection is not None:
            rejected[rejection] += 1
        else:
            approved.append(Sentence(day, pid, prompt.kind, text))
    return HomeResult(day, len(prompts), tuple(approved), tuple(sorted(rejected.items())))
