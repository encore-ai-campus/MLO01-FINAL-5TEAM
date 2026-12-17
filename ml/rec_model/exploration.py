"""Pick at most one eligible product for an explicitly designated home slot."""

from collections.abc import Mapping, Sequence
import random


def home_exploration_item(ordered_ids, counts, *, slot, rng=None):
    """Return an item ID or None to keep the original list with no exploration tag.

    Pass the full ranking of unique, display-eligible IDs after price checks.
    Counts are (impressions, clicked impressions) for this slot only. Pass None
    if the lookup failed. The caller owns I/O and impression logging.
    """
    if type(slot) is not int or not 1 <= slot <= 10 or not isinstance(counts, Mapping) or not counts:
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
    parameters = []
    observed = False
    for product in choices:
        pair = counts.get(product, (0, 0))
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        shown, clicked = pair
        if type(shown) is not int or type(clicked) is not int or not 0 <= clicked <= shown:
            return None
        observed |= shown > 0
        parameters.append((product, clicked + 1, shown - clicked + 1))
    if not observed:
        return None
    sampler = random if rng is None else rng
    return max(parameters, key=lambda row: sampler.betavariate(row[1], row[2]))[0]
