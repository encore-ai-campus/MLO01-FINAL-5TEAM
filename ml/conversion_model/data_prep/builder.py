"""Compute raw inputs and repeat views using the actions observed so far."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from ml.conversion_model.data_prep.contracts import Event, RawFeatures
from ml.conversion_model.data_prep.visits import Visit


@dataclass(frozen=True)
class Candidate:
    event: Event
    features: RawFeatures
    input_issue: str = ""
    repeat_view_count: int = 0


def build_candidates(visit: Visit) -> Iterator[Candidate]:
    products: set[str] = set()
    product_views: Counter[str] = Counter()
    views = carts = 0
    previous_time = visit.start
    for event in visit.events:
        if event.event_type == "purchase":
            break
        products.add(event.product_id)
        gap = int((event.time - previous_time).total_seconds())
        previous_time = event.time
        if event.event_type not in {"view", "cart"}:
            continue
        views += event.event_type == "view"
        carts += event.event_type == "cart"
        if event.event_type == "view":
            product_views[event.product_id] += 1

        price = None
        input_issue = ""
        if event.raw_price:
            try:
                price = Decimal(event.raw_price)
                if not price.is_finite() or price < 0:
                    raise InvalidOperation
            except InvalidOperation:
                price = None
                input_issue = "invalid_price"

        yield Candidate(event, RawFeatures(
            view_count=views,
            cart_count=carts,
            distinct_product_count=len(products),
            visit_elapsed_seconds=int((event.time - visit.start).total_seconds()),
            previous_event_gap_seconds=gap,
            is_cart=int(event.event_type == "cart"),
            price=price,
            price_missing=int(not event.raw_price),
            brand=event.brand,
            category_id=event.category_id,
        ), input_issue, repeat_view_count=max(product_views[event.product_id] - 1, 0))
