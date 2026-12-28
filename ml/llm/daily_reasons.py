"""Prepare one replay day's reason templates. No storage, scheduling or model client."""
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Callable, Iterable

from .generation import _parse


SCHEMA = Path(__file__).resolve().parents[2] / "libs/llm/evidence.schema.json"
# Exact Git bytes and the corresponding Windows checkout, respectively.
SCHEMA_HASHES = {
    "c03ad676c997cd3ab77d937e19586f4db0ccf9b2e873c56b4aa85a2a9c5dcedc",
    "3e70bcc938093cb8fc215d2638c7f7ea6ed29cf01f3ca3bbaa6a277102cf3f39",
}
STATISTICS = {"sales_rank", "view_rank", "price_change", "co_purchase", "view_to_purchase"}


def _text(value):
    if type(value) is not str or not value.strip():
        raise ValueError("Expected nonempty text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Invalid Unicode text") from None


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("Expected an aware UTC datetime")


def _boundary(stamp):
    if not isinstance(stamp, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T00:00:00(?:\.0{1,6})?(?:Z|\+00:00)", stamp
    ):
        raise ValueError("Invalid daily snapshot cutoff")
    return datetime.fromisoformat(stamp)


@dataclass(frozen=True, slots=True)
class Day:
    replay_run_id: str
    generation_version: str
    source_version: str
    cutoff_utc: datetime

    def __post_init__(self):
        for key in (self.replay_run_id, self.generation_version, self.source_version):
            _text(key)
        _utc(self.cutoff_utc)
        if self.cutoff_utc.time() != time.min:
            raise ValueError("Expected a replay day boundary")

    @classmethod
    def from_summary(cls, replay_run_id, generation_version, raw, *, boundary_time_utc):
        """Read version and cutoff from the selected data08/behavior.py summary.json."""
        source = _parse(raw)
        stamp = source.get("cutoff_utc") if isinstance(source, dict) else None
        cutoff = _boundary(stamp)
        if cutoff != _boundary(boundary_time_utc):
            raise ValueError("Snapshot and replay boundary differ")
        return cls(replay_run_id, generation_version, source.get("version"), cutoff)


@dataclass(frozen=True, slots=True)
class ReasonInput:
    day: Day
    product_id: str
    kind: str
    product_json: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Sentence:
    day: Day
    product_id: str
    kind: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class DailyResult:
    day: Day
    generated: int
    approved: tuple[Sentence, ...]

    @property
    def passed(self):
        return len(self.approved)

    @property
    def rejected(self):
        return self.generated - self.passed

    @property
    def pass_rate(self):
        return self.passed / self.generated if self.generated else None

    def metrics(self):
        """Return a JSON-safe summary without products, prompts or generated text."""
        return dict(replay_run_id=self.day.replay_run_id, cutoff_utc=self.day.cutoff_utc.isoformat(),
                    generation_version=self.day.generation_version, source_version=self.day.source_version,
                    generated=self.generated, passed=self.passed, rejected=self.rejected, pass_rate=self.pass_rate)


def _validator():
    from jsonschema import Draft202012Validator

    data = SCHEMA.read_bytes()
    if sha256(data).hexdigest() not in SCHEMA_HASHES:
        raise ValueError("Unexpected evidence schema bytes")
    spec = json.loads(data)
    # A daily product is not a conversational screen. Reuse only the shared product definition.
    product = {"$schema": spec["$schema"], "$defs": spec["$defs"], "$ref": "#/$defs/product"}
    Draft202012Validator.check_schema(product)
    return Draft202012Validator(product)


def _fact(day, fact):
    stamp = fact["cutoff_utc"]
    cutoff = datetime.fromisoformat(stamp) if stamp is not None else None
    if cutoff is not None and cutoff > day.cutoff_utc:
        raise ValueError("Evidence follows the daily cutoff")
    kind = fact["kind"]
    if kind in STATISTICS and (cutoff != day.cutoff_utc or fact["source_version"] != day.source_version):
        raise ValueError("Statistic does not belong to this snapshot")
    value = fact["datum"]
    low, high = value["value_num"], value["value_max"]
    if high is not None and low > high:
        raise ValueError("Reversed evidence range")
    if kind in {"price", "sales_rank", "view_rank"} and Decimal(value["value"]) != Decimal(str(low)):
        raise ValueError("Display value differs from evidence")


def _prepare(day, rows):
    validator = _validator()
    seen = set()
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            raise ValueError("Expected a reason kind and a product")
        kind, raw = row
        _text(kind)
        product = _parse(raw)
        if not validator.is_valid(product):
            raise ValueError("Invalid product evidence")
        key = product["product_id"], kind
        if key in seen:
            raise ValueError("Duplicate product and reason kind in a day")
        seen.add(key)
        facts = product["facts"]
        if len({fact["evidence_id"] for fact in facts}) != len(facts):
            raise ValueError("Duplicate evidence ID")
        for fact in facts:
            _fact(day, fact)
        yield ReasonInput(day, *key, raw)


def prepare_reasons(day: Day, rows: Iterable[tuple[str, str]], *,
                    generate: Callable[[ReasonInput], str],
                    check: Callable[[ReasonInput, str], bool]) -> DailyResult:
    """Check every input first. Only return a complete result after all PM decisions."""
    if not isinstance(day, Day) or not callable(generate) or not callable(check):
        raise ValueError("A snapshot, generator and evidence checker are required")
    if isinstance(rows, (dict, str, bytes)) or rows is None:
        raise ValueError("Expected product rows")
    inputs = tuple(_prepare(day, rows))
    return _generate(day, inputs, generate, check)


def _drop_numbers(request):
    # _prepare has already checked the full JSON. Preserve the original decimal precision here.
    facts = json.loads(request.product_json, parse_float=Decimal)["facts"]
    changes = [fact["datum"] for fact in facts if fact["kind"] == "price_change"]
    if len(changes) != 1 or changes[0]["type"] != "number":
        raise ValueError("Expected exactly one numeric price change")
    change, = changes
    display = change["value"]
    if not re.fullmatch(r"-[0-9]+(?:\.[0-9]+)?", display):
        raise ValueError("Expected a signed price decrease")
    if change["value_num"] >= 0 or Decimal(display) != change["value_num"]:
        raise ValueError("Price decrease does not match the displayed value")
    # Never infer a currency, convert to a percentage, or pass a quoted price.
    unit = change["unit"]
    if unit == "%" and change["value_num"] <= -100:
        raise ValueError("Expected a positive remaining price")
    return (display[1:] + unit,) if unit in {"원", "%"} else ()


def prepare_price_drops(day: Day, products: Iterable[str], *, generate, check_reason_text) -> DailyResult:
    """Adapt the shared price-drop checker without weakening prepare_reasons' bool contract."""
    if not isinstance(day, Day) or not callable(generate) or not callable(check_reason_text):
        raise ValueError("A snapshot, generator and shared evidence checker are required")
    if isinstance(products, (dict, str, bytes)) or products is None:
        raise ValueError("Expected daily products")
    inputs = tuple(_prepare(day, (("price_drop", raw) for raw in products)))
    numbers = {request.product_id: _drop_numbers(request) for request in inputs}

    def check(request, text):
        reason = check_reason_text(request.kind, text, numbers=numbers[request.product_id])
        if reason is not None:
            _text(reason)
        return reason is None

    return _generate(day, inputs, generate, check)


def _generate(day, inputs, generate, check):
    approved = []
    for request in inputs:
        text = generate(request)
        _text(text)
        decision = check(request, text)
        if type(decision) is not bool:
            raise ValueError("Missing or invalid evidence decision")
        if decision:
            approved.append(Sentence(day, request.product_id, request.kind, text))
    return DailyResult(day, len(inputs), tuple(approved))
