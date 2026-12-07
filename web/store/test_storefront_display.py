"""Check initial storefront HTML without a database or browser JavaScript."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import re
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from . import storefront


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
            context = storefront.store_context(request, "cart", self.at, visible_products)
        html = render_to_string("store_cart.html", context, request=request)
        return context, html, _Markup(html)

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
            "sort": "price-asc",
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
