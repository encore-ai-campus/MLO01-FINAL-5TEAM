"""Select optional home-only additions from a bounded, point-in-time product snapshot."""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from decimal import Decimal
from heapq import nsmallest
from math import isfinite

from .team_context import purchase_ids


@dataclass(frozen=True, slots=True)
class DisplayProduct:
    """A separate point-in-time row for an ID outside the ranking catalog."""

    category: str
    brand: str
    price: float
    as_of: int | float
    buyers_7d: int


@dataclass(frozen=True, slots=True)
class Listing:
    """UTC epoch seconds. A catalog observation alone cannot prove publication."""

    listed_at: int
    published_at: int
    observed_at: int
    active: bool
    display: DisplayProduct | None = None


@dataclass(frozen=True, slots=True)
class NewProductPool:
    """Provided explicitly by the caller, never derived from the evaluation period."""

    products: Mapping[int, Listing]
    since: int
    price_ratio: float
    max_extra: int
    prior_strength: float


def _valid_number(value):
    return type(value) in (int, float) and isfinite(value)


def _valid_window(row, since, at):
    if not isinstance(row, Listing) or row.active is not True:
        return False
    times = (row.listed_at, row.published_at, row.observed_at)
    return (all(_valid_number(t) for t in times)
            and since <= row.listed_at <= row.published_at <= row.observed_at <= at)


def _known(value):
    return isinstance(value, str) and value.strip().lower() not in ('', 'unknown', 'other')


def _metadata(row, at):
    if not isinstance(row, Mapping) or not _known(row.get('category')):
        return None
    observed = row.get('as_of', at)  # The serving adapter already checks the pinned catalog.
    if not _valid_number(observed) or observed > at:
        return None
    price = row.get('price')
    if not _valid_number(price) or price <= 0:
        return None
    # Keep decimal price boundaries and equal ratios intact without mutating the model inputs.
    return dict(row, price=Decimal(str(price)))


def _candidate(state, product, display, at):
    # Never insert a supplement into the ranking catalog or replace a pinned row.
    if product in state.metadata:
        return _metadata(state.metadata[product], at), state.popularity.get(product, 0), None
    if not isinstance(display, DisplayProduct) or not isinstance(display.brand, str):
        return None, 0, None
    if type(display.buyers_7d) is not int or display.buyers_7d < 0:
        return None, 0, None
    row = dict(category=display.category, brand=display.brand, price=display.price, as_of=display.as_of)
    return _metadata(row, at), display.buyers_7d, display


def _validate(pool, at):
    if not isinstance(pool, NewProductPool) or not isinstance(pool.products, Mapping):
        raise ValueError('Expected a dated product pool')
    if not _valid_number(at) or not _valid_number(pool.since) or pool.since > at:
        raise ValueError('Invalid publication window')
    if not _valid_number(pool.price_ratio) or pool.price_ratio < 1:
        raise ValueError('Invalid price ratio')
    if type(pool.max_extra) is not int or pool.max_extra < 1:
        raise ValueError('Invalid supplement limit')
    if not _valid_number(pool.prior_strength) or pool.prior_strength <= 0:
        raise ValueError('Invalid prior strength')


def _context(state, inputs, at):
    # Do not treat an already consumed iterator as evidence of zero purchases.
    for key in ('user_purchases', 'browser_purchases', 'current_events'):
        if not isinstance(inputs[key], (Sequence, Set)):
            raise ValueError('Expected reusable request history')
    blocked = purchase_ids(inputs['user_purchases']) | purchase_ids(inputs['browser_purchases'])
    seeds = {}
    for event in inputs['current_events']:
        if event.ts > at:
            raise ValueError('Future session event')
        blocked.add(event.item)
        row = _metadata(state.metadata.get(event.item), at)
        if event.action in (0, 1) and row:
            seeds[event.item] = (event.ts, row)
    return blocked, seeds


def _similarity(seed, candidate, ratio):
    if seed['category'] != candidate['category']:
        return None
    small, large = sorted((seed['price'], candidate['price']))
    if large > small * ratio:
        return None
    brand = seed.get('brand')
    same = _known(brand) and brand == candidate.get('brand')
    return not same, large / small


def _best_anchor(seeds, candidate, ratio):
    eligible = []
    for item, (ts, row) in seeds.items():
        score = _similarity(row, candidate, ratio)
        if score is not None:
            eligible.append((*score, -ts, item))
    return min(eligible, default=None)


def additions(pool, state, inputs, ranked, *, include_display=False):
    """Map extra IDs to anchors, optionally pairing each anchor with its display row."""
    at = inputs['prior_interest'].as_of
    _validate(pool, at)
    blocked, seeds = _context(state, inputs, at)
    blocked.update(ranked)
    ratio = Decimal(str(pool.price_ratio))
    choices = []
    for product, listing in pool.products.items():
        if type(product) is not int or not 0 < product < 2**63:
            raise ValueError('Expected a numeric catalog ID')
        if product in blocked or not _valid_window(listing, pool.since, at):
            continue
        candidate, buyers, display = _candidate(state, product, listing.display, at)
        if candidate is None:
            continue
        best = _best_anchor(seeds, candidate, ratio)
        if best is not None:
            mismatch, gap, _, anchor = best
            choices.append((mismatch, gap, -buyers, product, anchor, display))
    return {pid: (anchor, display) if include_display else anchor
            for *_, pid, anchor, display in nsmallest(pool.max_extra, choices)}
