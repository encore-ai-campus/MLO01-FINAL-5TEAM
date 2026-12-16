"""Check storefront HTML and cart prices from the selected catalog snapshot."""
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re
from unittest import skipUnless
from unittest.mock import patch

from django.db import OperationalError, connection
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase

from . import catalog_history, storefront
from .models import Cart, CartLine, Product


class _Markup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def by_id(self, identifier):
        return next(attrs for _, attrs in self.tags if attrs.get("id") == identifier)


class StorefrontDisplayTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.at = datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc)

    @staticmethod
    def card(identifier="1003461", *, price=489.07, unit="", historical=True):
        return {
            "id": identifier, "label": "상품 " + identifier,
            "brand": "sample", "brand_display": "sample",
            "category": "electronics", "category_display": "전자제품",
            "price": price, "source_price": price, "price_unit": unit,
            "historical": historical,
        }

    def request(self, path="/store/cart/"):
        request = self.factory.get(path)
        request.session = {}
        request.web_session_id = "bb5b657a-e091-4fbd-b1c4-e63710017f0c"
        return request

    def render_cart(self, lines, *, historical_catalog=False, visible_products=()):
        request = self.request()
        layout = ("observed_at", "source", "event_seq") if historical_catalog else None

        def snapshot(guest, *, at, resolved_cards):
            self.assertEqual(at, self.at)
            resolved_cards.update({card["id"]: card for card, _ in lines})
            return {
                "items": [{"product_id": card["id"], "quantity": qty} for card, qty in lines],
                "quantity": sum(qty for _, qty in lines), "total": 0, "revision": 3,
            }

        with patch.object(storefront, "history_order_columns", return_value=layout), \
                patch.object(storefront, "cart_snapshot", side_effect=snapshot):
            context = storefront.store_context(request, "cart", self.at, visible_products, departments=[])
        html = render_to_string("store_cart.html", context, request=request)
        return context, html, _Markup(html)

    def test_display_names_hide_identifiers_but_cart_controls_keep_ids(self):
        card = self.card("14701435")
        card["label"] = "수납장 1200mm #1435"
        context, html, _ = self.render_cart([(card, 1)])
        self.assertEqual(context["cart_lines"][0]["product"]["label"], "수납장 1200mm")
        self.assertIn('aria-label="수납장 1200mm 수량"', html)
        self.assertIn('data-qty-input="14701435"', html)
        self.assertIn('href="/store/products/14701435/"', html)
        self.assertEqual(card["label"], "수납장 1200mm #1435")
        self.assertEqual(storefront.product_label("상품 #14701435", card["id"]), "상품")
        self.assertEqual(storefront.product_label("HD 4500", card["id"]), "HD 4500")

    def text_by_id(self, html, identifier):
        match = re.search(
            r'<[^>]+\bid="' + re.escape(identifier) + r'"[^>]*>([^<]*)</', html,
        )
        self.assertIsNotNone(match, identifier)
        return match.group(1).strip()

    def summary_units(self, html):
        return [value.strip() for value in re.findall(
            r'<span\b[^>]*\bdata-cart-summary-unit(?:="[^"]*")?[^>]*>(.*?)</span>',
            html, re.S,
        )]

    def assert_neutral(self, context, html, markup, expected_total):
        shipping = context["shipping"]
        self.assertEqual(context["cart_total"], expected_total)
        self.assertEqual(shipping["final_total"], expected_total)
        self.assertEqual(shipping["shipping_fee"], 0)
        self.assertEqual(shipping["summary_unit"], "")
        self.assertFalse(shipping["apply_krw_shipping"])
        self.assertEqual(self.summary_units(html), ["", ""])
        self.assertIn("hidden", markup.by_id("store-shipping-progress"))
        self.assertIn("hidden", markup.by_id("store-shipping-row"))
        self.assertEqual(self.text_by_id(html, "store-shipping-fee"), "적용 안 함")
        self.assertEqual(self.text_by_id(html, "store-cart-total"),
                         self.text_by_id(html, "store-final-total"))

    def test_shipping_summary_keeps_krw_threshold_and_fee(self):
        for total, fee in ((0, 0), (25_000, 3_000), (99_999, 3_000), (100_000, 0), (150_000, 0)):
            with self.subTest(total=total):
                summary = storefront.shipping_summary(total, price_units=("원", "원"))
                self.assertTrue(summary["apply_krw_shipping"])
                self.assertEqual(summary["summary_unit"], "원")
                self.assertEqual(summary["shipping_fee"], fee)
                self.assertEqual(summary["final_total"], total + fee)

    def test_shipping_summary_never_adds_krw_fee_to_neutral_prices(self):
        for units, historical in ((("",), False), (("원", ""), False), (("원",), True), ((), True)):
            with self.subTest(units=units, historical=historical):
                summary = storefront.shipping_summary(
                    489.07, price_units=units, historical_catalog=historical,
                )
                self.assertFalse(summary["apply_krw_shipping"])
                self.assertEqual(summary["summary_unit"], "")
                self.assertEqual(summary["shipping_fee"], 0)
                self.assertEqual(summary["final_total"], 489.07)

    def test_initial_historical_cart_has_no_krw_unit_or_shipping(self):
        context, html, markup = self.render_cart([(self.card(), 2)], historical_catalog=True)
        self.assert_neutral(context, html, markup, 978.14)
        body = next(attrs for tag, attrs in markup.tags if tag == "body")
        self.assertIn(body["data-historical-catalog"], ("true", "1"))
        self.assertTrue(context["historical_catalog"])

    def test_initial_legacy_cart_preserves_krw_shipping_and_free_threshold(self):
        for price, fee, final in ((25_000, 3_000, 53_000), (50_000, 0, 100_000)):
            with self.subTest(price=price):
                card = self.card("wireless-mouse", price=price, unit="원", historical=False)
                context, html, markup = self.render_cart([(card, 2)])
                self.assertEqual(context["shipping"]["shipping_fee"], fee)
                self.assertEqual(context["shipping"]["final_total"], final)
                self.assertEqual(self.summary_units(html), ["원", "원"])
                self.assertNotIn("hidden", markup.by_id("store-shipping-progress"))
                self.assertNotIn("hidden", markup.by_id("store-shipping-row"))
                self.assertIn("원", self.text_by_id(html, "store-shipping-fee"))
                body = next(attrs for tag, attrs in markup.tags if tag == "body")
                self.assertIn(body["data-historical-catalog"], ("false", "0"))

    def test_initial_mixed_cart_has_neutral_summary(self):
        legacy = self.card("wireless-mouse", price=25_000, unit="원", historical=False)
        context, html, markup = self.render_cart([(self.card(), 1), (legacy, 1)])
        self.assert_neutral(context, html, markup, 25_489.07)

    def test_historical_catalog_keeps_empty_and_legacy_carts_neutral(self):
        legacy = self.card("wireless-mouse", price=25_000, unit="원", historical=False)
        for lines, total in (([], 0), ([(legacy, 1)], 25_000)):
            with self.subTest(lines=len(lines)):
                context, html, markup = self.render_cart(lines, historical_catalog=True)
                self.assertTrue(context["historical_catalog"])
                self.assert_neutral(context, html, markup, total)

    def test_visible_historical_card_keeps_empty_cart_neutral(self):
        context, html, markup = self.render_cart([], visible_products=(self.card(),))
        self.assertTrue(context["historical_catalog"])
        self.assert_neutral(context, html, markup, 0)

    def test_catalog_get_renders_filter_form_without_removed_script(self):
        request = self.request("/store/?category=electronics&sort=price-asc")
        result = {
            "products": [], "category_options": [("electronics", "전자제품")],
            "brand_options": [], "total_products": 0, "page": 1, "last_page": 1,
            "category": "electronics", "brand": "", "min_price": "", "max_price": "",
            "sort": "price-asc", "category_departments": [],
        }
        with patch.object(storefront, "catalog_time", return_value=self.at), \
                patch.object(storefront, "catalog_page", return_value=result), \
                patch.object(storefront, "history_order_columns", return_value=None), \
                patch.object(storefront, "cart_snapshot", return_value={
                    "items": [], "quantity": 0, "total": 0, "revision": 0,
                }):
            response = storefront.catalog(request)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn("catalog_filters.js", html)
        markup = _Markup(html)
        form = next(attrs for tag, attrs in markup.tags if tag == "form" and attrs.get("method", "").lower() == "get")
        self.assertEqual(form.get("method", "").lower(), "get")
        fields = {attrs.get("name") for tag, attrs in markup.tags if tag in ("input", "select")}
        self.assertTrue({"category", "brand", "min_price", "max_price", "sort"} <= fields)

    def test_unavailable_clock_or_menu_keeps_catalog_link_without_retrying_menu_read(self):
        for clock_failure in (False, True):
            with self.subTest(clock_failure=clock_failure):
                request = self.request("/store/home/")
                with patch.object(storefront, "catalog_time", return_value=self.at,
                                  side_effect=storefront.CatalogClockUnavailable("fixture") if clock_failure else None), \
                        patch.object(storefront, "catalog_categories", side_effect=OperationalError("fixture")) as menus:
                    response = storefront.home(request)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn('href="/store/"', html)
                self.assertNotIn('id="store-category-menu"', html)
                self.assertEqual(menus.call_count, 0 if clock_failure else 1)

    def test_receipt_survives_unavailable_navigation_without_inventing_categories(self):
        from uuid import uuid4
        from .screen_events import SESSION_COOKIE

        for clock_failure in (False, True):
            with self.subTest(clock_failure=clock_failure):
                checkout = uuid4()
                request = self.request(f"/store/complete/{checkout}/")
                request.COOKIES[SESSION_COOKIE] = request.web_session_id
                with patch.object(storefront, "guest_id", return_value=uuid4()), \
                        patch("store.purchase.load_receipt", return_value={"items": []}), \
                        patch.object(storefront, "catalog_time", return_value=self.at,
                                     side_effect=storefront.CatalogClockUnavailable("fixture") if clock_failure else None), \
                        patch.object(storefront, "catalog_categories", side_effect=OperationalError("fixture")) as menus:
                    response = storefront.complete(request, checkout)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn('href="/store/"', html)
                self.assertNotIn('id="store-category-menu"', html)
                self.assertEqual(menus.call_count, 0 if clock_failure else 1)


@skipUnless(connection.vendor == "postgresql", "Catalog history queries require PostgreSQL")
class CartPriceSnapshotTests(TestCase):
    """Run the PR #191 price cases through real catalog SQL, cart rows and HTML."""

    @classmethod
    def setUpTestData(cls):
        # Django's isolated test DB owns this fixture. TestCase rolls the table
        # and schema creation back after the class, leaving no catalog fixture.
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""
                CREATE TABLE catalog.product_history (
                    product_id bigint NOT NULL, observed_at timestamptz NOT NULL,
                    source text NOT NULL, event_seq bigint NOT NULL,
                    category_code text, category_id bigint, brand text, price numeric
                )
            """)

    def setUp(self):
        self.at = datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc)
        self.enterContext(patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 0))
        self.cart = Cart.objects.create(revision=7)

    def history(self, identifier, price, *, at=None):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO catalog.product_history
                    (product_id, observed_at, source, event_seq,
                     category_code, category_id, brand, price)
                VALUES (%s, %s, '2019-Nov.csv', 1,
                        'electronics.smartphone', 2053013555631882655, 'sample', %s)
            """, [int(identifier), at or self.at - timedelta(seconds=1), price])

    def render_cart(self):
        request = RequestFactory().get("/store/cart/", {"at": self.at.isoformat()})
        request.session = {"guest_id": str(self.cart.pk)}
        request.web_session_id = "bb5b657a-e091-4fbd-b1c4-e63710017f0c"
        context = storefront.store_context(request, "cart", self.at)
        return context, render_to_string("store_cart.html", context, request=request)

    def priced_companion(self):
        self.history("1004739", 73.5)
        CartLine.objects.create(cart=self.cart, product_id=1004739, quantity=2)

    def assert_missing_price(self, context, html, identifier):
        detail = context["initial_cart"]["line_details"][identifier]
        self.assertIsNone(detail["price"])
        self.assertIsNone(detail["subtotal"])
        self.assertEqual(context["initial_cart"]["total"], 147.0)
        self.assertEqual(context["cart_total"], 147.0)
        self.assertTrue(context["missing_prices"])
        self.assertEqual(html.count("가격 정보 없음"), 2)
        self.assertNotIn("개당 0", html)

    def test_zero_historical_price_stays_unknown_and_is_excluded_from_total(self):
        self.history("1003461", 0)
        CartLine.objects.create(cart=self.cart, product_id=1003461, quantity=3)
        self.priced_companion()

        context, html = self.render_cart()

        self.assert_missing_price(context, html, "1003461")
        zero_card = next(card for card in context["all_products"] if card["id"] == "1003461")
        self.assertEqual(zero_card["source_price"], 0.0)
        self.assertIsNone(zero_card["price"])
        self.assertEqual(context["initial_cart"]["quantity"], 5)

    def test_missing_or_future_only_history_never_uses_a_sample_price(self):
        # A stale display product must not fill a gap in the historical catalog.
        Product.objects.create(id="1003461", catalog_id=1003461, name="미확인 상품",
                               category="sample", price=99_000, art=90, description="fixture")
        CartLine.objects.create(cart=self.cart, product_id=1003461, quantity=3)
        self.priced_companion()

        for future_only in (False, True):
            with self.subTest(future_only=future_only):
                if future_only:
                    self.history("1003461", 99_000, at=self.at + timedelta(seconds=1))
                context, html = self.render_cart()
                self.assert_missing_price(context, html, "1003461")
                self.assertNotIn("99,000", html)

    def test_example_product_uses_won_and_matching_unit_and_line_amounts(self):
        sample = Product.objects.create(
            id="price-fixture-sample", catalog_id=-1000, name="예시 상품",
            category="sample", price=39_000, art=99, description="fixture",
        )
        CartLine.objects.create(cart=self.cart, product_id=sample.catalog_id, quantity=2)

        context, html = self.render_cart()

        detail = context["initial_cart"]["line_details"][sample.pk]
        self.assertEqual(detail["price"], 39_000.0)
        self.assertEqual(detail["subtotal"], 78_000.0)
        self.assertEqual(detail["price_unit"], "원")
        self.assertEqual(context["initial_cart"]["total"], 78_000.0)
        self.assertFalse(context["all_products"][0]["historical"])
        self.assertIn("개당 39,000원", html)
        self.assertIn('class="cart-line-price">78,000원', html)
        self.assertFalse(context["missing_prices"])
