"""Pick at most one eligible product for an explicitly designated home slot."""

from collections.abc import Mapping, Sequence
from math import isfinite
import random


def _pair(pair):
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        return False
    shown, clicked = pair
    return type(shown) is int and type(clicked) is int and 0 <= clicked <= shown


def _initial_counts(counts, strength, id_type):
    if strength is not None and (
            type(strength) not in (int, float) or not isfinite(strength) or strength <= 0):
        return None
    total = clicks = 0
    for product, pair in counts.items():
        if type(product) is not id_type or not str(product).strip() or not _pair(pair):
            return None
        total += pair[0]
        clicks += pair[1]
    if strength is None or clicks == 0:
        return 1, 1
    return strength * (clicks / total), strength * ((total - clicks) / total)


def _draw(sampler, alpha, beta):
    # A 100% window makes all scores exactly one. Draw only to break that tie.
    if beta == 0:
        return sampler.betavariate(1, 1)
    if alpha == 0:
        return 0.0
    return sampler.betavariate(alpha, beta)


def home_exploration_item(ordered_ids, counts, *, slot, rng=None, prior_strength=None):
    """Return an item ID or None to keep the original list with no exploration tag.

    Pass the full ranking of unique, display-eligible IDs after price checks.
    Counts are (impressions, clicked impressions) for this slot only. Pass None
    if the lookup failed and an empty mapping for a successful first lookup.
    With an explicit positive prior strength, use the same window prior for all
    items. Without clicks or an explicit strength, start from Beta(1, 1).
    Reject a malformed snapshot even if the bad item is outside the draw.
    The caller owns I/O and impression logging.
    """
    if type(slot) is not int or not 1 <= slot <= 10 or not isinstance(counts, Mapping):
        return None
    if (not isinstance(ordered_ids, Sequence) or isinstance(ordered_ids, (str, bytes, bytearray))
            or len(ordered_ids) <= 10):
        return None
    items = list(ordered_ids)
    # A count keyed by "11" must not turn product 11 into an unseen item.
    id_type = type(items[0])
    if (id_type not in (int, str)
            or any(type(i) is not id_type or not str(i).strip() for i in items)
            or len(set(items)) != len(items)):
        return None
    # Keep the other nine products in their original positions. The incumbent
    # competes with eligible products beyond the visible top ten.
    choices = [items[slot - 1], *items[10:]]
    initial = _initial_counts(counts, prior_strength, id_type)
    if initial is None:
        return None
    parameters = []
    for product in choices:
        pair = counts.get(product, (0, 0))
        if not _pair(pair):
            return None
        shown, clicked = pair
        alpha, beta = initial[0] + clicked, initial[1] + (shown - clicked)
        parameters.append((product, alpha, beta))
    sampler = random if rng is None else rng
    return max(parameters, key=lambda row: _draw(sampler, row[1], row[2]))[0]
