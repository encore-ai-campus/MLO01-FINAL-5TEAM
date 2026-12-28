"""Pick at most one eligible product for an explicitly designated home slot."""

from collections.abc import Mapping, Sequence
from math import isfinite
import random


def _pair(pair):
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        return False
    shown, clicked = pair
    return type(shown) is int and type(clicked) is int and 0 <= clicked <= shown


def _initial_counts(counts, strength):
    if strength is None:
        return 1, 1
    if type(strength) not in (int, float) or not isfinite(strength) or strength <= 0:
        return None
    total = clicks = 0
    for product, pair in counts.items():
        if not str(product).strip() or not _pair(pair):
            return None
        total += pair[0]
        clicks += pair[1]
    if total == 0:
        return 1, 1
    return strength * (clicks / total), strength * ((total - clicks) / total)


def _draw(sampler, alpha, beta):
    # At a window mean of exactly 0 or 1, use the endpoint itself.
    if alpha == 0 or beta == 0:
        return float(beta == 0)
    return sampler.betavariate(alpha, beta)


def home_exploration_item(ordered_ids, counts, *, slot, rng=None, prior_strength=None):
    """Return an item ID or None to keep the original list with no exploration tag.

    Pass the full ranking of unique, display-eligible IDs after price checks.
    Counts are (impressions, clicked impressions) for this slot only. Pass None
    if the lookup failed and an empty mapping for a successful first lookup.
    With an explicit positive prior strength, initialize unseen items from the
    impression-weighted click rate of the whole window. Otherwise retain Beta(1, 1).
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
            or len(set(items)) != len(items)
            or any(type(key) is not id_type for key in counts)):
        return None
    # Keep the other nine products in their original positions. The incumbent
    # competes with eligible products beyond the visible top ten.
    choices = [items[slot - 1], *items[10:]]
    initial = _initial_counts(counts, prior_strength)
    if initial is None:
        return None
    parameters = []
    for product in choices:
        pair = counts.get(product, (0, 0))
        if not _pair(pair):
            return None
        shown, clicked = pair
        alpha, beta = (clicked + 1, shown - clicked + 1) if shown else initial
        parameters.append((product, alpha, beta))
    sampler = random if rng is None else rng
    return max(parameters, key=lambda row: _draw(sampler, row[1], row[2]))[0]
