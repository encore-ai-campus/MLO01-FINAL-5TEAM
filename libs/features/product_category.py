"""Feature-only correction of the known December 2019 category reassignment."""
from datetime import datetime, timezone

DECEMBER = datetime(2019, 12, 1, tzinfo=timezone.utc).timestamp()
JANUARY = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()


def category_name(category_id, category_code):
    return str(category_code or category_id or 'unknown')


def december_category(product_id, timestamp, observed_category, reference):
    if reference is None or not DECEMBER <= timestamp < JANUARY:
        return observed_category
    row = reference.get(str(product_id), {})
    return category_name(row.get('category_id'), row.get('category_code'))
