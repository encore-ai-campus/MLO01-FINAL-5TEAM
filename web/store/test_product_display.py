"""Exercise PM #211 presentation data and signed detail routing in an isolated DB."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from . import catalog_history, product_display, recommendations
from .models import Cart, CartAction, CartLine, Product
from .replay_clock import ReplayClock
from .screen_events import SESSION_COOKIE


class CategoryDisplayTests(SimpleTestCase):
    def test_one_icon_table_covers_all_original_categories_and_common_guesses(self):
        icons = product_display.category_icons()
        names, guesses = product_display.category_maps()
        self.assertEqual(set(icons), set(names) | {"*"})
        self.assertEqual(len(icons), 136)
        common = product_display.category_icon()
        self.assertEqual(common, "category-icons/package.svg")
        for code, name in icons.items():
            path = product_display.category_icon(code)
            self.assertEqual(path, "category-icons/" + name + ".svg")
            self.assertTrue((Path(__file__).resolve().parent.parent / "static" / path).is_file(), path)
        for guessed_id in guesses:
            self.assertEqual(product_display.category_icon(guessed_id), common)
        for value in (None, "", "unknown.code", "기타", "../../outside"):
            self.assertEqual(product_display.category_icon(value), common)

    def test_original_code_precedes_guess_and_unknown_uses_other(self):
        guess = "2053013553559896355"
        self.assertEqual(product_display.category_display("electronics.smartphone", guess), "스마트폰")
        self.assertEqual(product_display.category_display(None, guess), "타이어")
        self.assertEqual(product_display.category_display(guess), "타이어")
        self.assertEqual(product_display.category_display("unlisted.code", guess), "타이어")
        self.assertEqual(product_display.category_display("unlisted.code", "999"), "기타")
        self.assertEqual(product_display.category_display(None), "기타")

    def test_translation_does_not_change_product_identity_or_source_category(self):
        card = catalog_history.make_card(
            7001, "2053013553559896355", None, 2053013553559896355,
            "fixture", 10, 10, historical=True,
        )
        self.assertEqual(card["category_display"], "타이어")
        self.assertEqual(card["category"], "2053013553559896355")
        self.assertEqual(card["category_id"], "2053013553559896355")
        self.assertIsNone(card["category_code"])
        self.assertEqual(card["category_icon"], product_display.category_icon())
        self.assertEqual(card["source_price"], 10)

    def test_root_opens_home_and_departments_keep_reference_labels_for_available_categories(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/store/home/")
        names, guesses = product_display.category_maps()
        self.assertEqual(len(names), 135)
        self.assertEqual(len(guesses), 139)
        departments = product_display.category_departments([*names, "unknown"])
        self.assertEqual(len(departments), 14)
        self.assertEqual({group["key"] for group in departments},
                         {code.split(".", 1)[0] for code in names} | {"other"})
        children = [child for group in departments for child in group["children"]]
        self.assertEqual(len(children), 135)
        self.assertEqual({child["key"]: child["label"] for child in children}, names)
        self.assertEqual(departments[-1]["key"], "other")
        self.assertEqual(departments[-1]["children"], [])
        from .storefront import base_context
        request = RequestFactory().get("/store/?category=computers.notebook")
        request.session = {}
        request.web_session_id = str(uuid4())
        # Base context accepts resolved navigation and stays safe on database error pages.
        for screen in ("home", "catalog", "detail", "cart", "complete"):
            context = base_context(request, screen, departments=departments)
            self.assertEqual(context["category_departments"], departments)
            self.assertEqual(context["selected_department"], "")
            self.assertEqual(context["category_title"], "노트북")
            self.assertEqual(context["active_department"], {"key": "computers", "label": "컴퓨터"})
            self.assertEqual(base_context(request, screen)["category_departments"], [])
        available = product_display.category_departments(["electronics.smartphone", "2053013553559896355"])
        self.assertEqual([group["key"] for group in available], ["electronics", "other"])
        self.assertEqual(available[0]["children"], [{"key": "electronics.smartphone", "label": "스마트폰"}])
        self.assertEqual(available[1]["children"], [])
        self.assertEqual(product_display.category_departments([]), [])
        self.assertEqual([g["key"] for g in product_display.category_departments(["unknown"])], ["other"])

    def test_search_combines_terms_before_sorting_and_paging(self):
        cards = [
            catalog_history.make_card(i, code, code, None, brand, price, price, historical=False)
            for i, code, brand, price in [
                (1, "electronics.smartphone", "apple", 20),
                (2, "electronics.smartphone", "apple", 10),
                (3, "electronics.smartphone", "samsung", 30),
                (4, "electronics.audio.headphone", "apple", 40),
            ]
        ]
        cards[0]["label"] = "초경량 스마트폰"
        with patch.object(catalog_history, "history_order_columns", return_value=None), \
                patch.object(catalog_history, "listed_sample_cards", return_value=cards), \
                patch.object(catalog_history, "apply_display_names"), patch.object(catalog_history, "PAGE_SIZE", 1):
            result = catalog_history.catalog_page(None, {"q": "  APPle   스마트폰 ", "sort": "price-asc", "page": "2"})
            self.assertEqual(result["search_query"], "APPle 스마트폰")
            self.assertEqual(result["total_products"], 2)
            self.assertEqual([p["id"] for p in result["products"]], ["1"])
            for term, count in (("전자기기", 4), ("초경량", 1), ("%", 0), ("   ", 4)):
                self.assertEqual(catalog_history.catalog_page(None, {"q": term})["total_products"], count)

    def test_invalid_department_is_rejected_before_catalog_access(self):
        for key in ("computers.%", "country%yard", "unlisted", "computers' OR 1=1 --"):
            with self.subTest(department=key), patch.object(catalog_history, "history_order_columns") as read:
                with self.assertRaisesMessage(ValueError, "상품 대분류"):
                    catalog_history.catalog_page(None, {"department": key})
                read.assert_not_called()


@skipUnless(connection.vendor == "postgresql", "Presentation names require PostgreSQL")
class ProductDisplayDatabaseTests(TestCase):
    at = datetime(2019, 11, 3, 12, tzinfo=timezone.utc)
    first = "9902110001"
    second = "9902110002"

    def setUp(self):
        catalog_history._CARDS_CACHE.clear()
        catalog_history._COLUMNS_CACHE.clear()
        self.addCleanup(catalog_history._CARDS_CACHE.clear)
        self.addCleanup(catalog_history._COLUMNS_CACHE.clear)
        self.enterContext(patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 0))
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""CREATE TABLE catalog.product_history (
                product_id bigint, category_code text, category_id bigint, brand text,
                price numeric, observed_at timestamptz, source text, event_seq bigint
            )""")
            cursor.execute("""CREATE TABLE catalog.product_display_names (
                product_id bigint PRIMARY KEY, display_name text
            )""")
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (self.first, "electronics.smartphone", 1, "fixture", 12.5, self.at, "pm211", 1),
                (self.second, None, 2053013553559896355, "fixture", 20, self.at, "pm211", 2),
            ])
            cursor.executemany("INSERT INTO catalog.product_display_names VALUES (%s,%s)", [
                (self.first, "시연 스마트폰"), (self.second, "시연 타이어"),
            ])

    def test_first_page_groups_only_visible_rows_in_one_pass(self):
        from django.test.utils import CaptureQueriesContext

        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,1,%s,%s,%s,'pm211',%s)", [
                (self.first, "old", "hidden", 8, self.at - timedelta(seconds=1), 3),
                (self.second, "deleted", "hidden", 0, self.at, 4),
                (3, "electronics.smartphone", "", 5, self.at, 5),
                (4, "electronics.smartphone", None, 6, self.at, 6),
                (5, "future", "future", 5, self.at + timedelta(seconds=1), 7),
            ])
        with CaptureQueriesContext(connection) as captured:
            result = catalog_history.catalog_page(self.at, {})
        self.assertEqual(result["total_products"], 3)
        self.assertEqual(result["brand_options"], ["fixture"])
        self.assertEqual([key for key, _ in result["category_options"]], ["electronics.smartphone"])
        self.assertEqual([p["id"] for p in result["products"]], [self.first, "4", "3"])
        self.assertEqual(sum("GROUPING SETS" in row["sql"] for row in captured), 1)
        empty = catalog_history.catalog_page(self.at - timedelta(days=1), {})
        self.assertEqual((empty["total_products"], empty["brand_options"], empty["category_options"]), (0, [], []))

    def test_catalog_search_uses_display_names_and_translated_categories(self):
        for term, expected in (("시연 FIXTURE 전자기기", self.first), ("타이어", self.second)):
            result = catalog_history.catalog_page(self.at, {"q": term})
            self.assertEqual([p["id"] for p in result["products"]], [expected])
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE catalog.product_display_names RENAME TO absent_display_names")
        result = catalog_history.catalog_page(self.at, {"q": "fixture 스마트폰"})
        self.assertEqual([p["id"] for p in result["products"]], [self.first])

    def test_names_are_read_in_one_batch_and_shared_by_list_detail_recommendations_recent(self):
        with CaptureQueriesContext(connection) as queries:
            cards = catalog_history.cards_for_product_ids(self.at, [self.first, self.second])
        names_queries = [q for q in queries if "FROM catalog.product_display_names" in q["sql"]]
        self.assertEqual(len(names_queries), 1)
        self.assertEqual(cards[self.first]["label"], "시연 스마트폰")
        self.assertEqual(cards[self.second]["label"], "시연 타이어")
        self.assertEqual(cards[self.second]["category_display"], "타이어")
        self.assertEqual(cards[self.first]["category_icon"], "category-icons/device-mobile.svg")
        self.assertEqual(cards[self.second]["category_icon"], "category-icons/package.svg")
        listed = catalog_history.catalog_page(self.at, {})["products"]
        self.assertEqual({c["id"]: c["label"] for c in listed},
                         {self.first: "시연 스마트폰", self.second: "시연 타이어"})
        payload = {"recommendations": [self.first],
                   "items": [{"item_id": self.first, "category": "electronics.smartphone", "score": 0.7}],
                   "recent_viewed_products": [self.second, self.first, self.second]}
        recommendations._display_cards(payload, self.at)
        self.assertEqual(payload["items"][0]["label"], cards[self.first]["label"])
        self.assertEqual(payload["items"][0]["category"], "electronics.smartphone")
        self.assertEqual(payload["items"][0]["score"], 0.7)
        self.assertEqual(payload["items"][0]["price"], 12.5)
        self.assertEqual(payload["items"][0]["category_icon"], cards[self.first]["category_icon"])
        self.assertEqual([c["id"] for c in payload["recent_viewed_products"]], [self.second, self.first])
        self.assertEqual(payload["recent_viewed_products"][0]["category_display"], "타이어")
        self.assertEqual(payload["recent_viewed_products"][0]["category_icon"], cards[self.second]["category_icon"])

    def department_rows(self):
        rows = [
            (9902113100, "computers", 5, "root"),
            (9902113101, "computers.notebook", 20, "portable"),
            (9902113102, "computers.components.cpu", 10, "parts"),
            (9902113103, "computersx.notebook", 15, "wrong-prefix"),
            (9902113104, "computers.future", 30, "future-category"),
            (9902113105, "country_yard.lawn_mower", 40, "garden"),
            (9902113106, "countryXyard.lawn_mower", 50, "wrong-underscore"),
            (9902113107, None, 5, "unknown"),
        ]
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (pid, code, None, brand, price, self.at, "department-fixture", i)
                for i, (pid, code, price, brand) in enumerate(rows)
            ])
            # The latest category wins; the old notebook observation must not reappear.
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (9902113108, "computers.notebook", None, "old-category", 80,
                 self.at - timedelta(seconds=1), "department-fixture", 80),
                (9902113108, "electronics.tablet", None, "moved-category", 80,
                 self.at, "department-fixture", 81),
                (9902113109, "computers.notebook", None, "future-observation", 90,
                 self.at + timedelta(seconds=1), "department-fixture", 90),
            ])

    def test_won_filter_uses_displayed_price_and_preserves_old_usd_links(self):
        self.department_rows()
        query = {"brand": "portable", "price_currency": "KRW",
                 "min_price": "28000", "max_price": "28000"}
        result = catalog_history.catalog_page(self.at, query)
        self.assertEqual(result["total_products"], 1)
        self.assertEqual(result["min_price"], "28000")
        for change in ({"min_price": "28001", "max_price": ""},
                       {"min_price": "", "max_price": "27999"}):
            self.assertEqual(catalog_history.catalog_page(self.at, {**query, **change})["total_products"], 0)
        old = catalog_history.catalog_page(self.at, {"min_price": "20", "brand": "portable"})
        self.assertEqual(old["min_price"], "28000")
        with self.assertRaises(ValueError):
            catalog_history.catalog_page(self.at, {**query, "min_price": "0.5"})

    def test_department_filters_exact_root_and_descendants_after_snapshot_before_pagination(self):
        self.department_rows()
        with patch.object(catalog_history, "PAGE_SIZE", 2):
            result = catalog_history.catalog_page(self.at, {
                "department": "computers", "sort": "price-asc", "page": "99",
            })
        self.assertEqual((result["total_products"], result["page"], result["last_page"]), (4, 2, 2))
        self.assertEqual([p["id"] for p in result["products"]], ["9902113101", "9902113104"])
        self.assertEqual(set(result["brand_options"]), {"root", "portable", "parts", "future-category"})
        self.assertEqual({key for key, _ in result["category_options"]},
                         {"computers", "computers.notebook", "computers.components.cpu", "computers.future"})
        self.assertEqual(result["category_title"], "컴퓨터")
        self.assertEqual(result["selected_department"], "computers")

    def test_department_and_exact_category_intersect_without_changing_raw_category(self):
        self.department_rows()
        result = catalog_history.catalog_page(self.at, {
            "department": "computers", "category": "computers.notebook",
            "min_price": "15", "max_price": "25", "brand": "portable",
        })
        self.assertEqual(result["total_products"], 1)
        self.assertEqual(result["products"][0]["category"], "computers.notebook")
        self.assertEqual(result["products"][0]["category_code"], "computers.notebook")
        self.assertEqual(result["brand_options"], ["portable"])
        self.assertEqual(result["category_title"], "노트북")
        empty = catalog_history.catalog_page(self.at, {
            "department": "electronics", "category": "computers.notebook",
        })
        self.assertEqual((empty["total_products"], empty["products"], empty["brand_options"]), (0, [], []))
        missing = catalog_history.catalog_page(self.at, {
            "department": "computers", "category": "computers.desktop",
        })
        self.assertEqual((missing["total_products"], missing["products"]), (0, []))
        self.assertEqual(missing["category_title"], "데스크톱")
        self.assertIn(("computers.desktop", "데스크톱"), missing["category_options"])
        desktop_options = [child for group in missing["category_option_groups"] for child in group["children"]
                           if child["key"] == "computers.desktop"]
        self.assertEqual(desktop_options, [{"key": "computers.desktop", "label": "데스크톱"}])
        self.assertNotIn("computers.desktop", {child["key"] for group in missing["category_departments"]
                                               for child in group["children"]})
        exact = catalog_history.catalog_page(self.at, {"category": "computers"})
        self.assertEqual([p["id"] for p in exact["products"]], ["9902113100"])

    def test_other_and_underscore_department_keep_original_keys_and_boundary(self):
        self.department_rows()
        garden = catalog_history.catalog_page(self.at, {"department": "country_yard"})
        self.assertEqual([p["id"] for p in garden["products"]], ["9902113105"])
        self.assertEqual(garden["brand_options"], ["garden"])
        other = catalog_history.catalog_page(self.at, {"department": "other"})
        self.assertEqual({p["id"] for p in other["products"]},
                         {self.second, "9902113100", "9902113103", "9902113104", "9902113106", "9902113107"})
        self.assertEqual(other["category_title"], "기타")
        self.assertEqual([g["key"] for g in other["category_option_groups"]], ["other"])
        options = {c["key"]: c["label"] for c in other["category_option_groups"][0]["children"]}
        self.assertEqual(options["2053013553559896355"], "타이어")
        self.assertEqual(options["unknown"], "기타")

    def test_sample_catalog_uses_the_same_department_and_exact_category_filters(self):
        for index, (key, code, price) in enumerate((
            ("pm211-notebook", "computers.notebook", 20),
            ("pm211-keyboard", "computers.peripherals.keyboard", 10),
            ("pm211-wrong-prefix", "computersx.notebook", 5),
            ("pm211-zero-price", "country_yard.lawn_mower", 0),
        )):
            Product.objects.create(pk=key, catalog_id=-9902113100-index, name=key,
                                   category=code, price=price, art=900+index, description="fixture")
        with patch.object(catalog_history, "history_order_columns", return_value=None):
            result = catalog_history.catalog_page(self.at, {"department": "computers", "sort": "price-asc"})
            exact = catalog_history.catalog_page(self.at, {
                "department": "computers", "category": "computers.notebook", "min_price": "15",
            })
            other = catalog_history.catalog_page(self.at, {"department": "other"})
        self.assertEqual([p["id"] for p in result["products"]], ["pm211-keyboard", "pm211-notebook"])
        self.assertEqual(result["total_products"], 2)
        self.assertEqual([g["key"] for g in result["category_option_groups"]], ["computers"])
        self.assertEqual([p["id"] for p in exact["products"]], ["pm211-notebook"])
        self.assertIn("pm211-wrong-prefix", {p["id"] for p in other["products"]})
        self.assertNotIn("pm211-notebook", {p["id"] for p in other["products"]})
        self.assertNotIn("pm211-zero-price", {p["id"] for p in result["products"] + other["products"]})
        self.assertEqual(result["category_departments"], other["category_departments"])
        with patch.object(catalog_history, "history_order_columns", return_value=None):
            categories = catalog_history.catalog_categories(self.at)
            zero_only = catalog_history.catalog_page(self.at, {"department": "country_yard"})
            zero_card = catalog_history.cards_for_product_ids(self.at, ["pm211-zero-price"])["pm211-zero-price"]
        self.assertEqual(zero_only["total_products"], 0)
        self.assertNotIn("country_yard.lawn_mower", {key for key, _ in categories})
        self.assertIsNone(zero_card["price"])
        self.assertEqual(zero_card["source_price"], 0)
        self.assertEqual(result["category_departments"],
                         product_display.category_departments(key for key, _ in categories))

    def test_listing_price_eligibility_matches_total_pages_categories_and_brand_options(self):
        rows = [
            (9902113200, "computers.desktop", 0, "zero-only"),
            (9902113201, "country_yard.lawn_mower", None, "missing-only"),
            (9902113202, "computers.notebook", 5, "priced-notebook"),
            (9902113203, "electronics.tablet", 10, "priced-tablet"),
            (9902113204, "computers.components.cpu", -1, "negative-only"),
            (9902113205, "unlisted.nan", Decimal("NaN"), "nan-only"),
            (9902113206, "unlisted.infinity", Decimal("Infinity"), "infinity-only"),
        ]
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (pid, code, None, brand, price, self.at, "price-fixture", index)
                for index, (pid, code, price, brand) in enumerate(rows)
            ])
        with patch.object(catalog_history, "PAGE_SIZE", 2):
            first = catalog_history.catalog_page(self.at, {"sort": "price-asc"})
            last = catalog_history.catalog_page(self.at, {"sort": "price-asc", "page": "99"})
        self.assertEqual((first["total_products"], first["last_page"], last["page"]), (4, 2, 2))
        self.assertEqual([p["id"] for p in first["products"] + last["products"]],
                         ["9902113202", "9902113203", self.first, self.second])
        self.assertEqual(set(first["brand_options"]), {"fixture", "priced-notebook", "priced-tablet"})
        self.assertEqual({key for key, _ in first["category_options"]},
                         {"electronics.smartphone", "2053013553559896355", "computers.notebook", "electronics.tablet"})
        self.assertEqual(catalog_history.catalog_categories(self.at), first["category_options"])
        self.assertNotIn("country_yard", {group["key"] for group in first["category_departments"]})
        for query, expected_ids in (
            ({"min_price": "", "max_price": ""}, {self.first, self.second, "9902113202", "9902113203"}),
            ({"min_price": "0"}, {self.first, self.second, "9902113202", "9902113203"}),
            ({"max_price": "0"}, set()),
            ({"min_price": "5", "max_price": "5"}, {"9902113202"}),
        ):
            with self.subTest(query=query):
                page = catalog_history.catalog_page(self.at, query)
                self.assertEqual({p["id"] for p in page["products"]}, expected_ids)
                self.assertEqual(page["total_products"], len(expected_ids))
                self.assertEqual(page["category_departments"], first["category_departments"])
        empty = catalog_history.catalog_page(self.at, {"category": "computers.desktop"})
        self.assertEqual((empty["total_products"], empty["brand_options"]), (0, []))
        self.assertIn(("computers.desktop", "데스크톱"), empty["category_options"])
        cards = catalog_history.cards_for_product_ids(self.at, ["9902113200", "9902113201"])
        self.assertEqual(set(cards), {"9902113200", "9902113201"})
        self.assertIsNone(cards["9902113200"]["price"])
        self.assertEqual(cards["9902113200"]["source_price"], 0)
        self.assertIsNone(cards["9902113201"]["source_price"])

    def test_listing_uses_latest_price_without_reviving_old_price_or_leaking_future_price(self):
        later, restored = self.at + timedelta(seconds=1), self.at + timedelta(seconds=2)
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (self.first, "electronics.smartphone", 1, "fixture", 0, later, "price-change", 3),
                (self.second, None, 2053013553559896355, "fixture", None, later, "price-change", 4),
                (9902113210, "computers.notebook", 3, "fixture", 0, self.at, "price-change", 5),
                (9902113210, "computers.notebook", 3, "fixture", 40, later, "price-change", 6),
                (self.first, "electronics.smartphone", 1, "fixture", 25, restored, "price-change", 7),
                (9902113210, "computers.notebook", 3, "fixture", 0, restored, "price-change", 8),
            ])
        for at, expected in ((self.at, {self.first, self.second}), (later, {"9902113210"}),
                             (restored, {self.first}), (self.at, {self.first, self.second})):
            with self.subTest(at=at):
                page = catalog_history.catalog_page(at, {"min_price": "1"})
                self.assertEqual({p["id"] for p in page["products"]}, expected)
                self.assertEqual(page["total_products"], len(expected))
                self.assertEqual(catalog_history.catalog_categories(at), page["category_options"])
        cards = catalog_history.cards_for_product_ids(later, [self.first, self.second])
        self.assertEqual(set(cards), {self.first, self.second})
        self.assertIsNone(cards[self.first]["price"])
        self.assertEqual(cards[self.first]["source_price"], 0)
        self.assertIsNone(cards[self.second]["price"])

    def test_navigation_uses_current_snapshot_before_customer_filters_and_time_changes(self):
        later = self.at + timedelta(seconds=1)
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (self.first, "electronics.tablet", 2, "fixture", 15, later, "pm211", 3),
                (9902113110, "computers.desktop", 3, "fixture", 20, later, "pm211", 4),
            ])
        with CaptureQueriesContext(connection) as queries:
            filtered = catalog_history.catalog_page(self.at, {
                "department": "electronics", "brand": "absent", "min_price": "999",
            })
        self.assertEqual(filtered["total_products"], 0)
        self.assertEqual(sum("FROM catalog.product_history" in q["sql"] for q in queries), 2)
        before = catalog_history.catalog_page(self.at, {})["category_departments"]
        self.assertEqual(filtered["category_departments"], before)
        self.assertEqual([group["key"] for group in before], ["electronics", "other"])
        self.assertEqual(before[0]["children"], [{"key": "electronics.smartphone", "label": "스마트폰"}])
        after = catalog_history.catalog_page(later, {})["category_departments"]
        self.assertEqual({child["key"] for group in after for child in group["children"]},
                         {"electronics.tablet", "computers.desktop"})
        self.assertEqual(catalog_history.catalog_page(self.at, {})["category_departments"], before)
        self.assertEqual(catalog_history.catalog_categories(self.at - timedelta(seconds=1)), [])

    def test_each_screen_uses_the_same_explicit_time_for_navigation(self):
        guest, checkout, browser = uuid4(), uuid4(), str(uuid4())
        self.client.cookies[SESSION_COOKIE] = browser
        expected = catalog_history.catalog_page(self.at, {})["category_departments"]
        paths = ("/store/home/", "/store/", f"/store/products/{self.first}/", "/store/cart/",
                 f"/store/complete/{checkout}/")
        with patch("store.replay_clock._read_current_clock", return_value=ReplayClock(
                "operator_paused", "navigation-fixture", self.at + timedelta(days=1))), \
                patch("store.storefront.guest_id", return_value=guest), \
                patch("store.purchase.load_receipt", return_value={"items": []}):
            for path in paths:
                with self.subTest(path=path), CaptureQueriesContext(connection) as queries:
                    response = self.client.get(path, {"at": self.at.isoformat()})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["category_departments"], expected)
                self.assertEqual(response.context["catalog_at"], self.at.isoformat())
                if path == "/store/":
                    self.assertEqual(sum("FROM catalog.product_history" in q["sql"] for q in queries), 2)

    def test_department_page_preserves_timestamp_and_filters_in_pagination_links(self):
        self.department_rows()
        with patch("store.storefront.catalog_time", return_value=self.at), \
                patch.object(catalog_history, "PAGE_SIZE", 2):
            response = self.client.get("/store/", {
                "department": "computers", "sort": "price-asc", "at": self.at.isoformat(),
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_department"], "computers")
        from urllib.parse import parse_qs, urlsplit
        next_query = parse_qs(urlsplit(response.context["next_url"]).query)
        self.assertEqual(next_query, {"department": ["computers"], "sort": ["price-asc"],
                                     "at": [self.at.isoformat()], "page": ["2"]})

    def test_missing_names_table_uses_catalog_label_and_keeps_outer_transaction_usable(self):
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE catalog.product_display_names RENAME TO absent_display_names")
        with transaction.atomic():
            cards = catalog_history.cards_for_product_ids(self.at, [self.first])
            self.assertEqual(cards[self.first]["label"], "fixture · 스마트폰")
            with connection.cursor() as cursor:
                cursor.execute("SELECT 21 * 2")
                self.assertEqual(cursor.fetchone(), (42,))
        self.assertFalse(connection.needs_rollback)

    def test_denied_names_select_keeps_outer_transaction_usable(self):
        role = "pm211_names_" + uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE ROLE {role} NOLOGIN")
            cursor.execute(f"GRANT USAGE ON SCHEMA catalog TO {role}")
            cursor.execute(f"SET LOCAL ROLE {role}")
        try:
            with transaction.atomic():
                self.assertEqual(product_display.product_display_names([self.first]), {})
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 21 * 2")
                    self.assertEqual(cursor.fetchone(), (42,))
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
        self.assertFalse(connection.needs_rollback)
        self.assertEqual(product_display.product_display_names([self.first]), {self.first: "시연 스마트폰"})

    def test_blank_or_missing_names_keep_the_catalog_label(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE catalog.product_display_names SET display_name = ' ' WHERE product_id = %s",
                           [self.first])
            cursor.execute("DELETE FROM catalog.product_display_names WHERE product_id = %s", [self.second])
        cards = catalog_history.cards_for_product_ids(self.at, [self.first, self.second])
        self.assertEqual(cards[self.first]["label"], "fixture · 스마트폰")
        self.assertEqual(cards[self.second]["label"], "fixture · 타이어")

    def test_cart_snapshot_and_dynamic_line_details_use_the_same_category_icon(self):
        from .views import cart_snapshot

        cart = Cart.objects.create()
        CartLine.objects.create(cart=cart, product_id=int(self.first), quantity=2)
        CartLine.objects.create(cart=cart, product_id=int(self.second), quantity=1)
        resolved = {}
        snapshot = cart_snapshot(cart.pk, at=self.at, resolved_cards=resolved)
        for pid in (self.first, self.second):
            self.assertEqual(snapshot["line_details"][pid]["category_icon"], resolved[pid]["category_icon"])
            self.assertEqual(snapshot["line_details"][pid]["label"], resolved[pid]["label"])
        self.assertEqual(snapshot["line_details"][self.first]["category_icon"], "category-icons/device-mobile.svg")
        self.assertEqual(snapshot["line_details"][self.second]["category_icon"], "category-icons/package.svg")

    def test_catalog_fragment_has_the_same_icon_context_without_a_base_page(self):
        with patch("store.storefront.catalog_time", return_value=self.at):
            response = self.client.get("/store/", HTTP_X_CATALOG_FRAGMENT="1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["default_category_icon"], "category-icons/package.svg")
        self.assertContains(response, '/static/category-icons/device-mobile.svg')
        self.assertContains(response, '/static/category-icons/package.svg')

    def test_browser_json_keeps_numeric_prices_and_total_without_mutating_catalog_prices(self):
        cart = Cart.objects.create()
        CartLine.objects.create(cart=cart, product_id=int(self.first), quantity=2)
        with patch("store.storefront.catalog_time", return_value=self.at), \
                patch("store.storefront.establish_guest", return_value=cart.pk):
            response = self.client.get(f"/store/products/{self.first}/")
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["product"]["price"], Decimal)
        html = response.content.decode()
        products = json.loads(re.search(r'<script id="store-products"[^>]*>(.*?)</script>', html, re.S)[1])
        initial_cart = json.loads(re.search(r'<script id="store-initial-cart"[^>]*>(.*?)</script>', html, re.S)[1])
        self.assertIsInstance(products[0]["price"], (int, float))
        self.assertEqual(products[0]["price"], 12.5)
        self.assertIsInstance(initial_cart["total"], (int, float))
        self.assertEqual(initial_cart["total"], 25)
        self.assertEqual(initial_cart["quantity"], 2)

    def test_receipt_refreshes_label_but_preserves_purchased_price_and_quantity(self):
        guest, checkout, browser = uuid4(), uuid4(), str(uuid4())
        self.client.cookies[SESSION_COOKIE] = browser
        receipt = {"items": [{"product_id": self.first, "label": "이전 표시명",
                              "category_code": "electronics.smartphone", "category_id": "1",
                              "category_icon": "category-icons/old-mapping.svg",
                              "quantity": 3, "price": 9.25, "price_unit": ""}]}
        with patch("store.storefront.guest_id", return_value=guest), \
                patch("store.storefront.catalog_time", return_value=self.at), \
                patch("store.purchase.load_receipt", return_value=deepcopy(receipt)):
            response = self.client.get(f"/store/complete/{checkout}/")
        self.assertEqual(response.status_code, 200)
        item = response.context["receipt"]["items"][0]
        self.assertEqual(item["label"], "시연 스마트폰")
        self.assertEqual(item["category_display"], "스마트폰")
        self.assertEqual(item["category_icon"], "category-icons/device-mobile.svg")
        self.assertEqual((item["price"], item["quantity"]), (9.25, 3))
        self.assertContains(response, "시연 스마트폰")


class DetailRecommendationProxyTests(TestCase):
    def setUp(self):
        self.guest = uuid4()
        self.browser = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = self.browser
        self.enterContext(patch.dict(os.environ, {"REDIS_URL": "redis://fixture"}))
        self.enterContext(patch("store.recommendations.guest_id", return_value=self.guest))
        self.marker = self.enterContext(patch("store.screen_reflection._marker_clear", return_value=True))
        self.at = datetime.now(timezone.utc)

    def headers(self, *, screen="detail", at=None):
        request = SimpleNamespace(web_session_id=self.browser, GET={"at": at} if at else {})
        token = recommendations.recommendation_screen_token(
            request, self.guest, screen, {"id": "9902110001", "category": "electronics.smartphone"},
        )
        return {"HTTP_X_RECOMMENDATION_CONTEXT": token,
                "HTTP_X_ACTION_CHECKPOINT": json.dumps({"pending": True, "last_action_position": None}),
                "HTTP_X_RECOMMENDATION_MODE": "popular"}

    def purchase(self, guest, pid, *, days=0):
        cart, _ = Cart.objects.get_or_create(pk=guest)
        row = CartAction.objects.create(cart=cart, event_id=uuid4(), action_type="purchase",
                                        product_id=pid, quantity_delta=0, target_quantity=1)
        if days:
            CartAction.objects.filter(pk=row.pk).update(created_at=self.at - timedelta(days=days))

    def test_signed_detail_uses_direct_path_ignores_popular_hint_and_excludes_only_current_guests_recent_purchases(self):
        self.purchase(self.guest, 1001)
        self.purchase(self.guest, 1001)
        self.purchase(self.guest, 1002, days=31)
        self.purchase(uuid4(), 1003)
        with patch("store.recommendations.read_clock", return_value=ReplayClock("no_replay", None, self.at)), \
                patch("store.recommendations.internal_request", return_value={"recommendations": []}) as upstream:
            response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(upstream.call_args.args[0], "/internal/recommendations/detail")
        sent = upstream.call_args.args[2]
        self.assertEqual(sent["excluded_ids"], [1001])
        self.assertTrue(sent["pending"])
        self.assertEqual(sent["current_product_id"], 9902110001)
        self.assertNotIn("popular_only", sent)

    def test_replay_does_not_mix_unscoped_cart_purchase_history(self):
        self.purchase(self.guest, 1001)
        with patch("store.recommendations.read_clock", return_value=ReplayClock("replaying", "run-211", self.at)), \
                patch("store.recommendations.internal_request", return_value={"recommendations": []}) as upstream:
            response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("excluded_ids", upstream.call_args.args[2])

    def test_signed_catalog_time_is_forwarded_and_bad_signature_never_calls_api(self):
        at = self.at - timedelta(hours=1)
        with patch("store.recommendations.read_clock", return_value=ReplayClock("no_replay", None, self.at)), \
                patch("store.recommendations.internal_request", return_value={"recommendations": []}) as upstream:
            response = self.client.get("/api/recommendations/", **self.headers(at=at.isoformat()))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(upstream.call_args.args[2]["replay_at"], at.isoformat())
            upstream.reset_mock()
            headers = self.headers()
            headers["HTTP_X_RECOMMENDATION_CONTEXT"] += "tampered"
            response = self.client.get("/api/recommendations/", **headers)
            self.assertEqual(response.status_code, 403)
            upstream.assert_not_called()

    def test_detail_passes_scoped_purchase_checkpoint_without_waiting_for_view(self):
        position = {"run_id": "run-211", "partition": 2, "offset": 90}

        def marker(query, *, kind, request_id):
            self.assertEqual(kind, "recommendation")
            self.assertTrue(request_id)
            self.assertEqual(query["raw_session_id"], "web-" + self.browser)
            self.assertEqual(query["replay_run_id"], "run-211")
            query["last_purchase_position"] = position
            return True

        self.marker.side_effect = marker
        with patch("store.recommendations.read_clock", return_value=ReplayClock("replaying", "run-211", self.at)), \
                patch("store.recommendations.internal_request", return_value={"recommendations": []}) as upstream:
            response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(upstream.call_args.args[2]["last_purchase_position"], position)
        self.assertTrue(upstream.call_args.args[2]["pending"])

    def test_unreadable_purchase_marker_does_not_return_possibly_purchased_products(self):
        self.marker.return_value = False
        with patch("store.recommendations.read_clock", return_value=ReplayClock("no_replay", None, self.at)), \
                patch("store.recommendations.internal_request") as upstream:
            response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 503)
        upstream.assert_not_called()
        self.assertEqual(self.marker.call_args.args[0]["replay_run_id"], None)
