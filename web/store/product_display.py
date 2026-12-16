"""Presentation-only names. Never use translated or guessed labels as model inputs."""

import csv
from functools import lru_cache
import logging
from pathlib import Path
import re

from django.db import DatabaseError, connection, transaction


logger = logging.getLogger(__name__)
DATA_DIR = Path(__file__).with_name("data")
DEPARTMENT_LABELS = {
    "electronics": "전자기기", "computers": "컴퓨터", "appliances": "가전",
    "apparel": "의류·신발", "accessories": "패션잡화", "furniture": "가구",
    "auto": "자동차용품", "sport": "스포츠", "kids": "유아동",
    "construction": "공구·건축", "country_yard": "정원", "medicine": "건강",
    "stationery": "문구", "other": "기타",
}


@lru_cache(maxsize=1)
def category_maps():
    mappings = []
    for filename, key in (("category_ko.csv", "category_code"),
                          ("category_id_guess_ko.csv", "category_id")):
        with (DATA_DIR / filename).open(encoding="utf-8-sig", newline="") as source:
            mappings.append({row[key]: row["category_ko"] for row in csv.DictReader(source)})
    return tuple(mappings)


def category_display(category_code=None, category_id=None):
    names, guesses = category_maps()
    code = str(category_code or "")
    identifier = str(category_id or "")
    # Some catalog paths expose the original numeric category ID as `category`.
    if not identifier and code.isascii() and code.isdecimal():
        identifier = code
    return names.get(code) or guesses.get(identifier) or "기타"


@lru_cache(maxsize=1)
def category_icons():
    with (DATA_DIR / "category_icons.csv").open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    icons = {row["category_code"]: row["icon_name"] for row in rows}
    known_codes, _ = category_maps()
    if len(rows) != len(icons) or set(icons) != set(known_codes) | {"*"}:
        raise ValueError("Category icons must cover every original category and one common fallback")
    if any(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) is None for name in icons.values()):
        raise ValueError("Category icon names must be local SVG basenames")
    return icons


def category_icon(category_code=None):
    """Only original category codes select specific icons; guesses share the common icon."""
    icons = category_icons()
    return f"category-icons/{icons.get(str(category_code or ''), icons['*'])}.svg"


def category_departments(available_categories=()):
    """Keep reference labels, but link only categories present in the selected catalog."""
    names, _ = category_maps()
    available = set(available_categories)
    departments = []
    for key, label in DEPARTMENT_LABELS.items():
        if key == "other":
            present = bool(available.difference(names))
        else:
            present = any(code == key or code.startswith(key + ".") for code in available)
        if not present:
            continue
        children = [{"key": code, "label": name} for code, name in names.items()
                    if code in available and code.split(".", 1)[0] == key]
        departments.append({"key": key, "label": label, "children": children,
                            "icon": category_icon(children[0]["key"] if children else None)})
    return departments


def category_option_groups(categories):
    """Group available original filter keys; guessed IDs remain under Other."""
    names, _ = category_maps()
    grouped = {key: [] for key in DEPARTMENT_LABELS}
    for code in categories:
        department = code.split(".", 1)[0] if code in names else "other"
        grouped[department].append({"key": code, "label": category_display(code)})
    return [{"key": key, "label": label, "children": grouped[key]}
            for key, label in DEPARTMENT_LABELS.items() if grouped[key]]


def matches_catalog_category(category, key):
    """Match a department, an exact filter value or the catalog's uncoded group."""
    if key == "other":
        names, _ = category_maps()
        return category not in names
    if key in DEPARTMENT_LABELS:
        return category == key or category.startswith(key + ".")
    return category == key


def category_title(category=None, department=None):
    return category_display(category) if category else DEPARTMENT_LABELS.get(department, "전체 상품")


def active_department(category=None, department=None):
    names, _ = category_maps()
    key = department if department in DEPARTMENT_LABELS else (
        category.split(".", 1)[0] if category in names else "other" if category else None
    )
    return {"key": key, "label": DEPARTMENT_LABELS[key]} if key else None


def product_display_names(product_ids):
    """Read a batch with a savepoint: optional table errors cannot abort a cart transaction."""
    numeric = {str(pid) for pid in product_ids}
    ids = [int(pid) for pid in numeric if pid.isascii() and pid.isdecimal()
           and len(pid) <= 19 and 0 < int(pid) < 2**63]
    if not ids or connection.vendor != "postgresql":
        return {}
    rows = _read_display_names("WHERE product_id = ANY(%s::bigint[])", [ids])
    return {str(pid): name for pid, name in rows or () if isinstance(name, str) and name.strip()}


def display_names_available():
    """Only join the optional table when both display columns are readable."""
    return connection.vendor == "postgresql" and _read_display_names("LIMIT 0", []) is not None


def _read_display_names(clause, params):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT product_id, display_name FROM catalog.product_display_names " + clause, params)
            return cursor.fetchall()
    except DatabaseError as exc:
        code = getattr(exc.__cause__, "sqlstate", None)
        if code not in {"42P01", "42501", "3F000", "42703"}:
            raise
        # Do not log SQL, connection strings, or identifiers supplied by a customer.
        logger.info("product_display_names unavailable sqlstate=%s; using catalog labels", code)
        return None


def apply_display_names(cards):
    names = product_display_names(card["id"] for card in cards)
    for card in cards:
        card["label"] = names.get(card["id"], card["label"])
    return cards
