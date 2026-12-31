"""Check storefront HTTP and rendered HTML against a fixed catalog fixture."""

import logging
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.db import OperationalError, connection
from django.test import SimpleTestCase, TestCase
from django.test.html import parse_html
from django.test.runner import DiscoverRunner
from django.urls import reverse
from price_contract import price_pattern
from store import catalog_history, storefront
from store.models import Product
from store.payments import FIXED_KRW_PER_USD
from store.replay_clock import ReplayClockUnavailable


RETRY = re.compile(r"다시\s*(?:시도|이용|접속)|재시도|잠시\s*후")
EMPTY = re.compile(r"(?:상품|결과)[이가]?\s*(?:없|존재하지|찾을 수 없)")


def elements(node):
    yield node
    for child in node:
        if not isinstance(child, str):
            yield from elements(child)


def text_content(node):
    return "".join(c if isinstance(c, str) else text_content(c) for c in node).strip()


def document(response):
    return parse_html(response.content.decode(response.charset))


def has_class(node, name):
    return name in dict(node.attributes).get("class", "").split()


def links(node):
    return [dict(e.attributes).get("href") for e in elements(node) if e.name == "a"]


def product_nodes(response, product_id):
    return [e for e in elements(document(response)) if dict(e.attributes).get("data-product-id") == product_id]


def check_prices(case, listing, detail, product, url):
    cards = product_nodes(listing, product["id"])
    case.assertEqual(len(cards), 1)
    case.assertIn(url, links(cards[0]))
    pattern = price_pattern(product["price"], historical=product["historical"], rate=FIXED_KRW_PER_USD)
    values = []
    for node, name in ((cards[0], "product-price"), (document(detail), "detail-final-price")):
        prices = [text_content(e) for e in elements(node) if has_class(e, name)]
        case.assertEqual(len(prices), 1, name)
        case.assertRegex(prices[0], pattern)
        values.append(prices[0])
    case.assertEqual("$" in values[0], "$" in values[1], "Currency changed on detail")


class RequiredStorefrontRunner(DiscoverRunner):
    def suite_result(self, suite, result, **kwargs):
        failures = super().suite_result(suite, result, **kwargs)
        if result.testsRun == 0 or result.skipped:
            self.log(
                f"Storefront CI requires all tests to run: {result.testsRun} run, {len(result.skipped)} skipped.",
                level=logging.ERROR,
            )
            return failures or 1
        return failures


class StorefrontCatalogViewTests(SimpleTestCase):
    AT = "2019-11-03T12:00:00Z"
    CATEGORY = "electronics"
    BRAND = "catalog-ci-brand"

    def setUp(self):
        self.catalog_url = reverse("store-catalog")
        self.enterContext(patch(
            "store.product_display.product_display_names",
            return_value={"9001": "CI display name"},
        ))
        self.products = [
            SimpleNamespace(pk="9001", category=self.CATEGORY, price=2400),
            SimpleNamespace(pk="9002", category=self.CATEGORY, price=900),
            SimpleNamespace(pk="9003", category=self.CATEGORY, price=1300),
            SimpleNamespace(pk="9004", category=self.CATEGORY, price=1800),
            SimpleNamespace(pk="9005", category=self.CATEGORY, price=300),
            SimpleNamespace(pk="9006", category="furniture", price=1000),
        ]
        brands = {product.pk: self.BRAND for product in self.products}
        brands["9004"] = "different-ci-brand"
        self.enterContext(patch.dict(catalog_history.SAMPLE_BRANDS, brands, clear=True))
        self.enterContext(patch.object(catalog_history, "history_order_columns", return_value=None))
        self.enterContext(patch.object(storefront, "history_order_columns", return_value=None))
        self.enterContext(patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 0))
        self.enterContext(patch.object(
            storefront, "cart_snapshot", return_value={"items": [], "quantity": 0, "total": 0, "revision": 0},
        ))
        self.clock = self.enterContext(patch.object(
            catalog_history, "read_clock",
            return_value=SimpleNamespace(at=datetime(2019, 11, 3, 12, tzinfo=timezone.utc)),
        ))
        self.sample_products = self.enterContext(patch.object(
            catalog_history.Product.objects, "order_by", return_value=self.products,
        ))
        self.enterContext(patch.object(
            catalog_history.Product.objects, "filter",
            side_effect=lambda *, pk__in: [product for product in self.products if product.pk in pk__in],
        ))

    def assert_product_ids(self, response, expected):
        self.assertEqual(response.status_code, 200)
        self.assertEqual([card["id"] for card in response.context["products"]], expected)
        for product_id in expected:
            self.assertEqual(len(product_nodes(response, product_id)), 1)

    def test_catalog_link_loads_the_same_product_and_price(self):
        listing = self.client.get(self.catalog_url, {"at": self.AT})
        self.assertEqual(listing.status_code, 200)
        self.assertFalse(listing.context.get("catalog_unavailable", False))
        self.assertContains(listing, self.BRAND)
        product = listing.context["products"][0]
        self.assertEqual((product["id"], product["price"]), ("9001", 2400))
        self.assertEqual(product["label"], "CI display name")
        self.assertContains(listing, "CI display name")
        detail_url = reverse("store-product", args=["9001"]) + listing.context["time_query"]

        detail = self.client.get(detail_url)
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.context.get("catalog_unavailable", False))
        self.assertEqual(detail.context["product"], product)
        self.assertIn(product["label"], text_content(document(detail)))
        self.assertFalse(product["historical"])
        check_prices(self, listing, detail, product, detail_url)

    def test_price_contract_rejects_partial_amounts_and_wrong_currencies(self):
        sample = price_pattern(2400)
        self.assertRegex("2,400 원", sample)
        for value in ("12,400원", "2400", "$2,400", "2,40원", "2,400원 할인"):
            with self.subTest(value=value):
                self.assertNotRegex(value, sample)

    def test_historical_price_uses_original_dollars_or_converted_won(self):
        pattern = price_pattern(1200, historical=True, rate=1400)
        for value in ("$1,200", "$ 1200", "1,680,000원"):
            self.assertRegex(value, pattern)
        for value in ("1,200원", "$1,680,000", "1,680,001원"):
            self.assertNotRegex(value, pattern)

    def test_filters_sort_both_ways_and_pagination_keep_the_query(self):
        filters = {
            "at": self.AT, "category": self.CATEGORY, "brand": self.BRAND,
            "min_price": "500", "max_price": "2500",
        }
        with patch.object(catalog_history, "PAGE_SIZE", 2):
            ascending = self.client.get(self.catalog_url, {**filters, "sort": "price-asc"})
            self.assert_product_ids(ascending, ["9002", "9003"])
            self.assertEqual(ascending.context["total_products"], 3)
            choices = [e for e in elements(document(ascending)) if e.name == "option"
                       and dict(e.attributes).get("value") == "price-asc" and "selected" in dict(e.attributes)]
            self.assertEqual(len(choices), 1)
            self.assertRegex(text_content(choices[0]), r"낮은\s*가격|저가|가격\s*오름차순|싼\s*순")
            next_url = ascending.context["next_url"]
            self.assertIn(next_url, links(document(ascending)))
            self.assertEqual(parse_qs(urlsplit(next_url).query), {
                key: [value] for key, value in {**filters, "sort": "price-asc", "page": "2"}.items()
            })

            second = self.client.get(self.catalog_url + next_url)
            self.assert_product_ids(second, ["9001"])
            self.assertEqual((second.context["page"], second.context["last_page"]), (2, 2))
            self.assertIn(second.context["previous_url"], links(document(second)))
            self.assertEqual(parse_qs(urlsplit(second.context["previous_url"]).query), {
                key: [value] for key, value in {**filters, "sort": "price-asc", "page": "1"}.items()
            })

            descending = self.client.get(self.catalog_url, {**filters, "sort": "price-desc"})
            self.assert_product_ids(descending, ["9001", "9003"])

    def test_fragment_renders_filtered_results_without_the_full_page(self):
        fragment = self.client.get(self.catalog_url, {"category": "furniture"}, HTTP_X_CATALOG_FRAGMENT="1")
        self.assert_product_ids(fragment, ["9006"])
        self.assertTemplateUsed(fragment, "_store_catalog_results.html")
        self.assertTemplateNotUsed(fragment, "store_catalog.html")

    def test_empty_result_shows_the_empty_state(self):
        response = self.client.get(self.catalog_url, {"category": "catalog-ci-missing"})
        self.assert_product_ids(response, [])
        self.assertEqual(response.context["total_products"], 0)
        notices = [text_content(e) for e in elements(document(response)) if has_class(e, "catalog-empty")]
        self.assertEqual(len(notices), 1)
        self.assertRegex(notices[0], EMPTY)
        self.assertFalse(response.context.get("catalog_unavailable", False))

    def test_missing_product_returns_404(self):
        response = self.client.get(reverse("store-product", args=["9999"]))
        self.assertEqual(response.status_code, 404)
        self.assertNotRegex(response.content.decode(response.charset), RETRY)

    def test_invalid_filters_and_catalog_times_return_400(self):
        for filters in (
            {"page": "0"}, {"sort": "invalid"}, {"min_price": "30", "max_price": "20"},
            {"at": "2019-11-03T12:00:00"}, {"at": "2019-11-03T12:00:01Z"},
        ):
            with self.subTest(filters=filters):
                response = self.client.get(self.catalog_url, filters)
                self.assertEqual(response.status_code, 400)
                self.assertNotRegex(response.content.decode(response.charset), RETRY)
        self.sample_products.assert_not_called()

    def assert_outage_responses(self):
        full_page = self.client.get(self.catalog_url)
        self.assertEqual(full_page.status_code, 200)
        self.assertTrue(full_page.context["catalog_unavailable"])
        message = full_page.context["unavailable_message"]
        self.assertRegex(message, RETRY)
        notices = [text_content(e) for e in elements(document(full_page)) if dict(e.attributes).get("role") == "status"]
        self.assertIn(message, notices)
        self.assertFalse(product_nodes(full_page, "9001"))
        self.assertFalse(any(has_class(e, "catalog-empty") for e in elements(document(full_page))))

        fragment = self.client.get(self.catalog_url, HTTP_X_CATALOG_FRAGMENT="1")
        self.assertEqual(fragment.status_code, 503)
        self.assertEqual(fragment.content.decode(fragment.charset).strip(), message)

    def test_database_unavailable_has_full_page_and_fragment_error_contract(self):
        self.sample_products.side_effect = OperationalError("CI database unavailable")
        self.assert_outage_responses()

    def test_replay_clock_unavailable_has_full_page_and_fragment_error_contract(self):
        self.clock.side_effect = ReplayClockUnavailable("CI replay clock unavailable")
        self.assert_outage_responses()
        self.sample_products.assert_not_called()


class StorefrontPostgresTests(TestCase):
    BEFORE = datetime(2019, 11, 3, 12, tzinfo=timezone.utc)
    PRICE_CHANGE = BEFORE + timedelta(minutes=1)
    FIRST_VISIBLE = BEFORE + timedelta(minutes=2)
    AFTER = BEFORE + timedelta(minutes=3)
    CATEGORY = "electronics.smartphone"

    @classmethod
    def setUpTestData(cls):
        if connection.vendor != "postgresql":
            raise RuntimeError("Storefront integration requires PostgreSQL.")
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""
                CREATE TABLE catalog.product_history (
                    product_id bigint NOT NULL, observed_at timestamptz NOT NULL,
                    source text NOT NULL, event_seq bigint NOT NULL,
                    category_code text, category_id bigint, brand text, price numeric
                )
            """)
            cursor.executemany("""
                INSERT INTO catalog.product_history
                    (product_id, observed_at, source, event_seq, category_code, category_id, brand, price)
                VALUES (%s, %s, 'storefront-ci.csv', %s, %s, 1, 'catalog-ci', %s)
            """, [
                (900101, cls.BEFORE, 1, cls.CATEGORY, 1200),
                (900101, cls.PRICE_CHANGE, 2, cls.CATEGORY, 2400),
                (900102, cls.FIRST_VISIBLE, 3, cls.CATEGORY, 1400),
                (900103, cls.BEFORE, 4, cls.CATEGORY, 1700),
                (900104, cls.BEFORE, 5, "furniture", 800),
            ])
        Product.objects.create(
            id="900102", catalog_id=900102, name="CI legacy product",
            category=cls.CATEGORY, price=99_000, art=90, description="fixture",
        )

    def setUp(self):
        self.enterContext(patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 0))
        self.enterContext(patch.object(
            catalog_history, "read_clock", return_value=SimpleNamespace(at=self.AFTER),
        ))

    def catalog(self, at, **filters):
        response = self.client.get(reverse("store-catalog"), {"at": at.isoformat(), **filters})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("catalog_unavailable", False))
        return response

    def test_list_and_detail_show_price_as_of_observation_time(self):
        for at, price in ((self.BEFORE, 1200), (self.PRICE_CHANGE, 2400), (self.AFTER, 2400)):
            with self.subTest(at=at, expected_price=price):
                listing = self.catalog(at, category=self.CATEGORY)
                card = next(card for card in listing.context["products"] if card["id"] == "900101")
                self.assertEqual(card["price"], price)
                self.assertTrue(card["historical"])
                detail_url = reverse("store-product", args=["900101"]) + listing.context["time_query"]

                detail = self.client.get(detail_url)
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.context["product"], card)
                check_prices(self, listing, detail, card, detail_url)

    def test_future_product_is_hidden_until_first_observation(self):
        early = self.catalog(self.BEFORE)
        self.assertNotIn("900102", [card["id"] for card in early.context["products"]])
        detail_url = reverse("store-product", args=["900102"])
        self.assertEqual(self.client.get(detail_url, {"at": self.BEFORE.isoformat()}).status_code, 404)

        visible = self.catalog(self.FIRST_VISIBLE)
        self.assertEqual(len(product_nodes(visible, "900102")), 1)
        detail = self.client.get(detail_url, {"at": self.FIRST_VISIBLE.isoformat()})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["product"]["price"], 1400)

    def test_sql_filters_latest_prices_and_sorts_results_in_both_directions(self):
        filters = {"category": self.CATEGORY, "brand": "catalog-ci", "max_price": "1800"}
        before = self.catalog(self.BEFORE, sort="price-asc", **filters)
        after = self.catalog(self.AFTER, sort="price-asc", **filters)
        descending = self.catalog(self.AFTER, sort="price-desc", **filters)
        self.assertEqual([card["id"] for card in before.context["products"]], ["900101", "900103"])
        self.assertEqual([card["id"] for card in after.context["products"]], ["900102", "900103"])
        self.assertEqual([card["id"] for card in descending.context["products"]], ["900103", "900102"])
