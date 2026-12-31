"""시각이 정해진 상품 목록과 추천 카드에 같은 카탈로그 값을 제공한다."""

from collections import OrderedDict
from datetime import UTC
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import logging
from math import isfinite
import os
from threading import Lock
import time

from django.db import OperationalError, connection
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import Product
from .product_display import (
    DEPARTMENT_LABELS, active_department, apply_display_names, category_departments, category_display, category_icon, category_maps,
    category_option_groups, category_title, display_names_available, matches_catalog_category,
)
from .replay_clock import ReplayClockUnavailable, read_clock


CATALOG_CACHE_TTL_S = max(0.0, float(os.environ.get("CATALOG_CACHE_TTL_S", "5.0")))
_CATALOG_CACHE_MAX = 1024
_CATALOG_CACHE_LOCK = Lock()
_COLUMNS_CACHE = {}
_CARDS_CACHE = OrderedDict()
_CATEGORY_CACHE = OrderedDict()
_CATEGORY_CACHE_MAX = 16
_HISTORY_CATEGORY = "COALESCE(NULLIF(category_code, ''), category_id::text, 'unknown')"
_LISTED_PRICE = "price > 0 AND price < 'Infinity'"


PAGE_SIZE = 48
SAMPLE_BRANDS = {
    "air-earbuds": "샘플 오디오",
    "portable-speaker": "샘플 오디오",
    "mechanical-keyboard": "샘플 데스크",
    "wireless-mouse": "샘플 데스크",
}
PUBLIC_SAMPLE_META = {
    "1004856": ("2053013555631882655", "electronics.smartphone", "samsung", 128.42),
    "1004767": ("2053013555631882655", "electronics.smartphone", "samsung", 242.63),
    "1005115": ("2053013555631882655", "electronics.smartphone", "apple", 949.47),
    "4804056": ("2053013554658804075", "electronics.audio.headphone", "apple", 160.57),
}
PRICE_ORDER = {
    "default": "product_id DESC",
    "price-asc": "price ASC NULLS LAST, product_id DESC",
    "price-desc": "price DESC NULLS LAST, product_id DESC",
}


class CatalogClockUnavailable(Exception):
    pass


def catalog_time(request):
    """요청에 명시한 과거 시각 또는 현재 재생 시각으로 카드를 고정한다."""
    raw = request.GET.get("at")
    try:
        requested = parse_datetime(raw) if raw is not None else None
    except (ValueError, OverflowError):
        requested = None
    if raw is not None and (requested is None or not timezone.is_aware(requested)):
        raise ValueError("시간대가 있는 ISO 8601 시각이 필요합니다.")
    try:
        clock = read_clock(request)
    except ReplayClockUnavailable as exc:
        raise CatalogClockUnavailable("재생 시각을 확인할 수 없습니다.") from exc
    if requested and requested > clock.at:
        raise ValueError("현재 시각 이후의 상품은 조회할 수 없습니다.")
    return requested or clock.at


def history_order_columns():
    if connection.vendor != "postgresql":
        return None
    cache_key = _catalog_database_key()
    if CATALOG_CACHE_TTL_S > 0:
        now = time.monotonic()
        with _CATALOG_CACHE_LOCK:
            cached = _COLUMNS_CACHE.get(cache_key)
            if cached is not None and now < cached[0]:
                return cached[1]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT attname FROM pg_catalog.pg_attribute
            WHERE attrelid = to_regclass('catalog.product_history')
              AND attnum > 0 AND NOT attisdropped
        """)
        columns = {row[0] for row in cursor.fetchall()}
    if not columns:
        result = None
    else:
        for layout in (("observed_at", "source", "event_seq"), ("observed_time_utc", "source_file", "source_row")):
            if columns.issuperset(layout):
                result = layout
                break
        else:
            raise OperationalError("상품 이력의 시각·원본·순번 열을 확인할 수 없습니다.")
    if CATALOG_CACHE_TTL_S > 0:
        with _CATALOG_CACHE_LOCK:
            _COLUMNS_CACHE[cache_key] = (time.monotonic() + CATALOG_CACHE_TTL_S, result)
    return result


def category_label(value):
    return category_display(value)


def history_snapshot(order_columns, restrict_ids=False, *, include_time=False):
    # 속성 조건은 이력 중 최신 행을 고른 *뒤* 적용해야 예전 브랜드·가격이 다시 나타나지 않는다.
    at_column, source_column, sequence_column = order_columns
    id_condition = "AND product_id = ANY(%s)" if restrict_ids else ""
    selected_time = f", {at_column} AS snapshot_at" if include_time else ""
    return f"""
        SELECT DISTINCT ON (product_id) product_id,
               {_HISTORY_CATEGORY} AS category,
               category_code, category_id, brand, NULLIF(price, 0) AS price, price AS source_price {selected_time}
        FROM catalog.product_history
        WHERE {at_column} <= %s {id_condition}
        ORDER BY product_id DESC, {at_column} DESC, {source_column} DESC, {sequence_column} DESC
    """


def make_card(pid, category, code, category_id, brand, price, source_price, *, historical):
    brand_display = brand if brand and brand != "unknown" else "브랜드 미제공"
    display = category_display(code or category, category_id)
    if source_price is not None:
        source_price = float(source_price)
        if not isfinite(source_price):
            price = source_price = None
    return {
        "id": str(pid), "category": category, "category_code": code,
        "category_id": str(category_id) if category_id is not None else None, "source_price": source_price,
        "category_display": display, "brand": brand, "brand_display": brand_display, "price": price,
        "category_icon": category_icon(code or category),
        "price_unit": "" if historical else "원", "label": f"{brand_display} · {display}",
        "historical": historical,
    }


def sample_card(product):
    meta = PUBLIC_SAMPLE_META.get(product.pk)
    if meta is not None:
        category_id, category_code, brand, source_price = meta
        return make_card(
            product.pk, category_code, category_code, category_id, brand,
            source_price, source_price, historical=True,
        )
    return make_card(product.pk, product.category, None, None, SAMPLE_BRANDS.get(product.pk),
                     product.price or None, product.price, historical=False)


def _catalog_database_key():
    settings = connection.settings_dict
    return (connection.alias, connection.vendor, settings.get("NAME"),
            settings.get("HOST"), settings.get("PORT"), settings.get("USER"))


def _cache_covers(at, valid_from, valid_until):
    return at is None or (
        (valid_from is None or valid_from <= at)
        and (valid_until is None or at < valid_until)
    )


def cards_for_product_ids(at, product_ids):
    wanted = {str(pid) for pid in product_ids}
    if not wanted:
        return {}
    use_cache = CATALOG_CACHE_TTL_S > 0 and len(wanted) <= 20
    cache_key = None
    if use_cache:
        cache_key = (_catalog_database_key(), at is None, tuple(sorted(wanted)))
        now = time.monotonic()
        with _CATALOG_CACHE_LOCK:
            entry = _CARDS_CACHE.get(cache_key)
            if entry is not None:
                expires_at, valid_from, valid_until, cached_cards = entry
                if now < expires_at and _cache_covers(at, valid_from, valid_until):
                    _CARDS_CACHE.move_to_end(cache_key)
                    return {pid: dict(card) for pid, card in cached_cards.items()}
                if now >= expires_at:
                    _CARDS_CACHE.pop(cache_key, None)

    numeric = {
        pid for pid in wanted if pid.isascii() and pid.isdecimal()
        and len(pid) <= 19 and int(pid) <= 2**63 - 1
    }
    cards = {}
    valid_from = valid_until = None
    columns = history_order_columns() if numeric else None
    if columns:
        ids = [int(pid) for pid in numeric]
        with connection.cursor() as cursor:
            if use_cache:
                # Read the cards and their shared validity window in one MVCC
                # snapshot. Missing products also bound the window at first arrival.
                cursor.execute(f"""
                    WITH snapshot AS MATERIALIZED (
                        {history_snapshot(columns, restrict_ids=True, include_time=True)}
                    ), bounds AS (
                        SELECT (SELECT max(snapshot_at) FROM snapshot) AS valid_from,
                               (SELECT min({columns[0]}) FROM catalog.product_history
                                WHERE product_id = ANY(%s) AND {columns[0]} > %s) AS valid_until
                    )
                    SELECT snapshot.*, bounds.valid_from, bounds.valid_until
                    FROM bounds LEFT JOIN snapshot ON TRUE
                """, [at, ids, ids, at])
                rows = cursor.fetchall()
                valid_from, valid_until = rows[0][-2:]
                rows = [row[:7] for row in rows if row[0] is not None]
            else:
                cursor.execute(history_snapshot(columns, restrict_ids=True), [at, ids])
                rows = cursor.fetchall()
            for row in rows:
                card = make_card(*row, historical=True)
                cards[card["id"]] = card
        # Do not fill an absent historical row from a later cart product snapshot.
        wanted -= numeric
    if wanted:
        for product in Product.objects.filter(pk__in=wanted):
            cards[product.pk] = sample_card(product)
    apply_display_names(list(cards.values()))
    if use_cache:
        snapshot = {pid: dict(card) for pid, card in cards.items()}
        # Include DB read time in the TTL so a slow reload cannot extend staleness.
        expires_at = now + CATALOG_CACHE_TTL_S
        with _CATALOG_CACHE_LOCK:
            # Appended/backfilled history or sample edits can remain invisible
            # until this TTL expires; hits never extend the TTL.
            _CARDS_CACHE[cache_key] = (expires_at, valid_from, valid_until, snapshot)
            _CARDS_CACHE.move_to_end(cache_key)
            while len(_CARDS_CACHE) > _CATALOG_CACHE_MAX:
                _CARDS_CACHE.popitem(last=False)
    return cards


def listed_history_snapshot(columns):
    # Filter after selecting the latest row so an older priced observation cannot reappear.
    # PostgreSQL sorts NaN above Infinity; both must stay out of priced listings.
    return f"SELECT * FROM ({history_snapshot(columns)}) AS latest WHERE {_LISTED_PRICE}"


def listed_sample_cards():
    cards = (sample_card(product) for product in Product.objects.order_by("art", "pk"))
    return [card for card in cards if card["price"] is not None and card["price"] > 0]


def _category_periods(columns, hour):
    # A category stays visible while any product in it is listed. Group initial
    # rows by first change and sort only this hour's changes. A zero price ends
    # the previous period, so filter prices after computing the next observation.
    at_column, source_column, sequence_column = columns
    with connection.cursor() as cursor:
        cursor.execute(f"""
            WITH changes AS MATERIALIZED (
                SELECT product_id, {_HISTORY_CATEGORY} AS category, price, {at_column} AS start_at,
                       lead({at_column}) OVER (
                           PARTITION BY product_id ORDER BY {at_column}, {source_column}, {sequence_column}
                       ) AS end_at
                FROM catalog.product_history
                WHERE {at_column} > %s AND {at_column} < %s + interval '1 hour'
            ), periods AS (
                SELECT category, NULL::timestamptz AS start_at, end_at
                FROM ({history_snapshot(columns)}) AS baseline
                LEFT JOIN (
                    SELECT product_id, min(start_at) AS end_at FROM changes GROUP BY product_id
                ) AS first_change USING (product_id)
                GROUP BY category, end_at
                HAVING bool_or({_LISTED_PRICE})
                UNION ALL
                SELECT category, start_at, end_at FROM changes WHERE {_LISTED_PRICE}
            ), visible AS (
                SELECT category, unnest(range_agg(tstzrange(start_at, end_at, '[)'))) AS period
                FROM periods
                GROUP BY category
            )
            SELECT category, lower(period), upper(period) FROM visible ORDER BY category, period
        """, [hour, hour, hour])
        return tuple(((key, category_label(key)), start, end) for key, start, end in cursor.fetchall())


class _CategoryWindow:
    def __init__(self):
        self.lock = Lock()
        self.expires_at = 0.0
        self.periods = ()

    def read(self, columns, hour):
        # Serialize only this window's fill. Do not hold the card/metadata lock during SQL.
        requested_at = time.monotonic()
        with self.lock:
            if requested_at >= self.expires_at:
                started_at = time.monotonic()
                self.periods = _category_periods(columns, hour)
                self.expires_at = started_at + CATALOG_CACHE_TTL_S
            return self.periods


def _cached_categories(columns, at):
    # The hour partitions storage only. Visibility uses the exact request time,
    # including backward seeks and gaps when no product in a category is listed.
    hour = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    key = (_catalog_database_key(), columns, hour)
    with _CATALOG_CACHE_LOCK:
        window = _CATEGORY_CACHE.get(key)
        if window is None:
            window = _CATEGORY_CACHE[key] = _CategoryWindow()
        _CATEGORY_CACHE.move_to_end(key)
        if len(_CATEGORY_CACHE) > _CATEGORY_CACHE_MAX:
            _CATEGORY_CACHE.popitem(last=False)
    return [item for item, start, end in window.read(columns, hour) if _cache_covers(at, start, end)]


def catalog_categories(at):
    columns = history_order_columns()
    if columns and CATALOG_CACHE_TTL_S > 0 and at is not None and timezone.is_aware(at):
        return _cached_categories(columns, at)
    if columns:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT DISTINCT category FROM ({listed_history_snapshot(columns)}) AS s ORDER BY category", [at])
            keys = [row[0] for row in cursor.fetchall()]
    else:
        keys = sorted({card["category"] for card in listed_sample_cards()})
    return [(key, category_label(key)) for key in keys]


def price_limit(value):
    if not value:
        return None
    try:
        if len(value) > 40:
            raise InvalidOperation
        result = Decimal(value)
        if not result.is_finite() or result < 0 or result.adjusted() > 307:
            raise InvalidOperation
    except InvalidOperation:
        raise ValueError("가격에는 0 이상의 숫자를 입력해 주세요.") from None
    return result


def catalog_filters(query):
    sort = query.get("sort", "default")
    page = query.get("page", "1")
    if sort not in PRICE_ORDER or not page.isascii() or not page.isdecimal() or len(page) > 9 or int(page) == 0:
        raise ValueError("페이지 또는 정렬 값이 올바르지 않습니다.")
    low, high = price_limit(query.get("min_price")), price_limit(query.get("max_price"))
    if low is not None and high is not None and low > high:
        raise ValueError("최저 가격은 최고 가격 이하여야 합니다.")
    department = query.get("department", "")
    if department and department not in DEPARTMENT_LABELS:
        raise ValueError("상품 대분류를 확인해 주세요.")
    return query.get("category", ""), query.get("brand", ""), low, high, sort, int(page), department


def searchable_snapshot(snapshot):
    """Search the visible names of the latest priced rows before counting and paging."""
    names, guesses = category_maps()
    labels = {code: f"{DEPARTMENT_LABELS[code.split('.', 1)[0]]} {label}" for code, label in names.items()}
    labels.update({key: f"기타 {label}" for key, label in guesses.items()})
    join, name = "", "NULL"
    if display_names_available():
        join = "LEFT JOIN catalog.product_display_names AS n ON n.product_id = s.product_id"
        name = "regexp_replace(n.display_name, '(^|[[:space:]]+)#[0-9]{4,}[[:space:]]*$', '')"
    sql = f"""
        SELECT s.*, lower(concat_ws(' ', s.brand, {name},
               coalesce(labels ->> s.category, labels ->> s.category_id::text, '기타'))) AS search_text
        FROM ({snapshot}) AS s
        {join}
        CROSS JOIN (SELECT %s::jsonb AS labels) AS translations
    """
    return sql, json.dumps(labels, ensure_ascii=False)


def matches_search(card, terms):
    department = active_department(card["category"]) or {}
    text = " ".join((card["label"], card["brand_display"], card["category_display"],
                     department.get("label", ""))).lower()
    return all(term in text for term in terms)


def _filter_prices(query, historical):
    # Old bookmarks used the source currency. New forms always carry KRW.
    from .payments import FIXED_KRW_PER_USD
    currency = query.get("price_currency", "")
    if currency not in ("", "KRW"):
        raise ValueError("가격 단위를 확인해 주세요.")
    fields = {}
    for key in ("min_price", "max_price"):
        value = price_limit(query.get(key))
        if value is None:
            fields[key] = ""
        elif currency == "KRW":
            if value != value.to_integral_value() or value > 10**15:
                raise ValueError("원화 가격은 정수로 입력해 주세요.")
            fields[key] = str(int(value))
        elif historical:
            fields[key] = str(int((value * FIXED_KRW_PER_USD).to_integral_value(rounding=ROUND_HALF_UP)))
        else:
            fields[key] = str(value)
    return fields


def _filter_sql(conditions, params, filters, terms, won_filter):
    from .payments import FIXED_KRW_PER_USD

    brand, low, high = filters
    for expr, value in (("brand = %s", brand),
                        ("price >= %s", low), ("price <= %s", high)):
        if value is not None and value != "":
            if won_filter and expr.startswith("price "):
                # Match the exact whole-won value displayed, including half-up boundaries.
                expr = expr.replace("price ", "ROUND(price::numeric * %s) ")
                params.append(FIXED_KRW_PER_USD)
            conditions.append(expr)
            params.append(value)
    for term in terms:
        conditions.append("strpos(search_text, %s) > 0")
        params.append(term)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    return where, params


def _filter_samples(samples, brand, low, high, won_filter):
    from .payments import FIXED_KRW_PER_USD

    result = []
    for item in samples:
        if brand and item["brand"] != brand:
            continue
        price = item["price"]
        if price is not None and won_filter and item["historical"]:
            price = (Decimal(str(price)) * FIXED_KRW_PER_USD).to_integral_value(rounding=ROUND_HALF_UP)
        if low is not None and (price is None or price < low):
            continue
        if high is not None and (price is None or price > high):
            continue
        result.append(item)
    return result


def _catalog_facets(cursor, source, department_filter, category_filter, product_filter):
    snapshot, snapshot_params = source
    department_where, department_params = department_filter
    brand_scope, category_params = category_filter
    where, params = product_filter
    started = time.monotonic()
    try:
        if not where:
            # With no filters the department and category choices are identical.
            # Aggregate first so the temporary result contains groups, not all cards.
            cursor.execute(f"""
                WITH facets AS MATERIALIZED (
                    SELECT category, brand, grouping(category, brand) AS kind, count(*) AS qty
                    FROM ({snapshot}) AS visible
                    GROUP BY GROUPING SETS ((category), (brand), ())
                )
                SELECT ARRAY(SELECT category FROM facets WHERE kind = 1 ORDER BY category),
                       ARRAY(SELECT brand FROM facets WHERE kind = 2 AND NULLIF(brand, '') IS NOT NULL ORDER BY brand),
                       (SELECT qty FROM facets WHERE kind = 3)
            """, snapshot_params)
            categories, brands, total = cursor.fetchone()
            return categories, brands, total, categories
        cursor.execute(f"""
            WITH snapshot AS MATERIALIZED ({snapshot})
            SELECT ARRAY(SELECT DISTINCT category FROM snapshot {department_where} ORDER BY category),
                   ARRAY(SELECT DISTINCT brand FROM snapshot WHERE NULLIF(brand, '') IS NOT NULL
                         {brand_scope} ORDER BY brand),
                   (SELECT count(*) FROM snapshot {where}),
                   ARRAY(SELECT DISTINCT category FROM snapshot ORDER BY category)
        """, [*snapshot_params, *department_params, *category_params, *params])
        return cursor.fetchone()
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= 1:
            logging.getLogger(__name__).warning(
                "stage=catalog_facets filtered=%s elapsed_ms=%.0f", bool(where), elapsed * 1000)


def catalog_page(at, query):
    category, brand, low, high, sort, requested_page, department = catalog_filters(query)
    search_query = " ".join(query.get("q", "").replace("\x00", " ").split())[:100]
    terms = search_query.lower().split()
    known_categories, _ = category_maps()
    columns = history_order_columns()
    price_fields = _filter_prices(query, bool(columns))
    won_filter = query.get("price_currency") == "KRW"
    if columns:
        snapshot = listed_history_snapshot(columns)
        snapshot_params = [at]
        if terms:
            snapshot, labels = searchable_snapshot(snapshot)
            snapshot_params.append(labels)
        department_conditions, department_params = [], []
        if department == "other":
            department_conditions.append("NOT (category = ANY(%s::text[]))")
            department_params.append(list(known_categories))
        elif department:
            department_conditions.append("(category = %s OR category LIKE %s)")
            # country_yard contains an underscore: it must be literal in LIKE.
            department_params.extend([department, department.replace("_", r"\_") + ".%"])
        department_where = " WHERE " + " AND ".join(department_conditions) if department_conditions else ""
        category_conditions, category_params = list(department_conditions), list(department_params)
        if category:
            category_conditions.append("category = %s")
            category_params.append(category)
        brand_scope = " AND " + " AND ".join(category_conditions) if category_conditions else ""
        where, params = _filter_sql(list(category_conditions), list(category_params),
                                    (brand, low, high), terms, won_filter)
        # 카테고리·브랜드 선택지와 필터를 통과한 총수를 동일한 스냅샷에서 집계한다.
        with connection.cursor() as cursor:
            categories, brands, total, available_categories = _catalog_facets(
                cursor, (snapshot, snapshot_params), (department_where, department_params),
                (brand_scope, category_params), (where, params))
            last_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(requested_page, last_page)
            cursor.execute(f"""
                SELECT product_id, category, category_code, category_id, brand, price, source_price
                FROM ({snapshot}) AS snapshot {where}
                ORDER BY {PRICE_ORDER[sort]} LIMIT %s OFFSET %s
            """, [*snapshot_params, *params, PAGE_SIZE, (page - 1) * PAGE_SIZE])
            products = [make_card(*row, historical=True) for row in cursor.fetchall()]
    else:
        samples = listed_sample_cards()
        available_categories = {p["category"] for p in samples}
        if department:
            samples = [p for p in samples if matches_catalog_category(p["category"], department)]
        categories = sorted({p["category"] for p in samples})
        selected = [p for p in samples if not category or p["category"] == category]
        brands = sorted({p["brand"] for p in selected if p["brand"]})
        selected = _filter_samples(selected, brand, low, high, won_filter)
        if terms:
            apply_display_names(selected)
            selected = [p for p in selected if matches_search(p, terms)]
        if sort != "default":
            direction = 1 if sort == "price-asc" else -1
            selected.sort(key=lambda p: (p["price"] is None, (p["price"] or 0) * direction))
        total = len(selected)
        last_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(requested_page, last_page)
        products = selected[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    # A selected category can legitimately have no products at this time or in
    # this department. Keep its option so submitting the form preserves the filter.
    if category and category not in categories:
        categories = sorted([*categories, category])
    if columns or not terms:
        apply_display_names(products)
    return {
        "search_query": search_query,
        "products": products, "category_options": [(c, category_label(c)) for c in categories],
        "category_departments": category_departments(available_categories),
        "category_option_groups": category_option_groups(categories),
        "selected_department": department, "category_title": category_title(category, department),
        "active_department": active_department(category, department),
        "brand_options": brands, "total_products": total, "page": page, "last_page": last_page,
        "category": category, "brand": brand, **price_fields, "sort": sort,
    }
