from time import monotonic
"""Cart and checkout must agree on the catalog at the selected replay time."""

from contextlib import nullcontext
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse

from .purchase import PurchaseError, prepare
from .views import cart_snapshot


class CartHistoryTests(SimpleTestCase):
    def setUp(self):
        self.product = SimpleNamespace(
            pk="1004856", catalog_id=1004856, category="electronics.smartphone",
            price=128, art=1,
        )
        self.cart = SimpleNamespace(pk=uuid4(), revision=4, save=MagicMock())
        self.line = SimpleNamespace(pk=1, product_id=1004856, quantity=2, save=MagicMock())
        self.lines = [self.line]
        self.clock = SimpleNamespace(
            at=datetime(2019, 11, 2, 0, 0, 30, tzinfo=timezone.utc), run_id="history-test",
        )

        # The ORM boundary is a fixture; totals, admission rules, checkout
        # messages and HTTP responses all run through production functions.
        carts = self.enterContext(patch("store.views.Cart.objects"))
        locked = carts.select_for_update.return_value
        locked.filter.return_value = locked
        locked.first.return_value = self.cart
        locked.get_or_create.return_value = (self.cart, False)
        locked.values_list.return_value.first.side_effect = lambda: self.cart.revision

        lines = self.enterContext(patch("store.views.CartLine.objects"))
        rows = lines.filter.return_value
        rows.order_by.return_value = rows
        rows.first.side_effect = lambda: self.lines[0] if self.lines else None
        rows.count.side_effect = lambda: len(self.lines)
        rows.values_list.side_effect = lambda *names, **kwargs: [
            tuple(getattr(line, name) for name in names) for line in self.lines
        ]

        products = self.enterContext(patch("store.views.Product.objects"))
        products.filter.return_value.order_by.return_value = [self.product]
        products.filter.return_value.exists.return_value = True
        products.filter.return_value.__iter__.side_effect = lambda: iter([self.product])

        actions = self.enterContext(patch("store.views.CartAction.objects"))
        actions.filter.return_value.first.return_value = None
        actions.filter.return_value.filter.return_value.exists.return_value = False
        actions.filter.return_value.order_by.return_value.values_list.return_value.first.return_value = None
        self.create_action = actions.create

        self.enterContext(patch("django.db.transaction.Atomic.__enter__", return_value=None))
        self.enterContext(patch("django.db.transaction.Atomic.__exit__", return_value=False))
        self.enterContext(patch("store.views.transaction.set_rollback"))
        self.enterContext(patch("store.views.guest_id", return_value=self.cart.pk))
        self.enterContext(patch("store.views.history_order_columns",
                                return_value=("observed_at", "source", "event_seq")))
        self.read_clock = self.enterContext(
            patch("store.views.catalog_time", side_effect=lambda request: self.clock.at),
        )
        self.enterContext(patch("store.purchase.db_budget", side_effect=lambda deadline: nullcontext()))
        self.enterContext(patch("store.purchase.remaining_seconds", return_value=10))
        self.enterContext(patch("store.purchase.reserve", side_effect=self.reserve))
        self.client = Client()

    @staticmethod
    def reserve(store, keys, signature, mode, bundle=""):
        return ["pending", "reservation", bundle] if bundle else ["missing"]

    def card(self, price):
        return {
            "id": self.product.pk, "historical": True,
            "category_id": "2053013555631882655", "category_code": "electronics.smartphone",
            "brand": "samsung", "price": price, "source_price": price,
        }

    def checkout(self):
        payload = {
            "checkout_id": str(uuid4()), "mode": "cart", "cart_revision": self.cart.revision, "raw_session_id": f"web-{uuid4()}",
            "items": [{"product_id": self.product.pk, "quantity": self.line.quantity,
                       "event_id": f"web:{uuid4()}", "sequence": 1}],
        }
        return prepare(payload, self.cart.pk, None, self.clock, object(),
                       ["checkout", "active"], "signature", monotonic() + 10)

    def post(self, name, **values):
        return self.client.post(
            reverse(name), data={"event_id": str(uuid4()), "product_id": self.product.pk, **values},
            content_type="application/json",
        )

    def test_cart_and_checkout_agree_at_each_selected_history_time(self):
        cases = [
            (datetime(2019, 11, 2, 0, 0, 30, tzinfo=timezone.utc), 73.50, 147.0),
            (datetime(2019, 11, 2, 0, 1, 30, tzinfo=timezone.utc), 88.50, 177.0),
        ]
        for at, price, expected_total in cases:
            with self.subTest(at=at):
                self.clock.at = at
                card = self.card(price)

                def historical_cards(requested_at, product_ids):
                    self.assertEqual(requested_at, at)
                    self.assertEqual(list(product_ids), [self.product.pk])
                    return {self.product.pk: card}

                with patch("store.views.cards_for_product_ids", side_effect=historical_cards), \
                     patch("store.purchase.cards_for_product_ids", side_effect=historical_cards):
                    resolved = {}
                    snapshot = cart_snapshot(self.cart.pk, at=at, resolved_cards=resolved)
                    checkout = json.loads(self.checkout()[2])["items"][0]

                self.assertEqual(snapshot["total"], expected_total)
                self.assertEqual(resolved[self.product.pk]["price"], price)
                self.assertEqual(checkout["card"]["price"] * checkout["quantity"], expected_total)
                self.assertEqual(json.loads(checkout["wire"])["price"], price)

    def test_missing_history_does_not_use_sample_price_and_checkout_is_rejected(self):
        with patch("store.views.cards_for_product_ids", return_value={}), \
             patch("store.purchase.cards_for_product_ids", return_value={}):
            resolved = {}
            snapshot = cart_snapshot(self.cart.pk, at=self.clock.at, resolved_cards=resolved)
            with self.assertRaises(PurchaseError) as caught:
                self.checkout()
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(snapshot["items"], [{"product_id": self.product.pk, "quantity": 2}])
        self.assertEqual(snapshot["total"], 0)
        self.assertEqual(resolved, {})

    def test_rewound_public_product_can_decrease_but_cannot_increase(self):
        with patch("store.views.cards_for_product_ids", return_value={}):
            decrease = self.post("cart-update", quantity=1)
            increase = self.post("cart-update", quantity=2)
        self.assertEqual(decrease.status_code, 200)
        self.assertEqual(decrease.json()["cart"]["quantity"], 1)
        self.assertEqual(decrease.json()["cart"]["total"], 0)
        self.assertEqual(increase.status_code, 404)
        self.assertEqual(self.line.quantity, 1)
        self.create_action.assert_called_once()

    def test_public_sample_cannot_be_added_before_its_first_history(self):
        self.lines.clear()
        with patch("store.views.cards_for_product_ids", return_value={}):
            response = self.post("cart-add")
        self.assertEqual(response.status_code, 404)
        self.create_action.assert_not_called()

    def test_snapshot_without_explicit_time_uses_the_request_clock(self):
        request = RequestFactory().get("/api/cart/")
        with patch("store.views.cards_for_product_ids", return_value={self.product.pk: self.card(73.5)}) as lookup:
            snapshot = cart_snapshot(self.cart.pk, request=request)
        self.assertEqual(snapshot["total"], 147)
        self.read_clock.assert_called_once_with(request)
        lookup.assert_called_once_with(self.clock.at, [self.product.pk])

    def test_preview_without_history_table_keeps_the_sample_price(self):
        with patch("store.views.history_order_columns", return_value=None), \
             patch("store.catalog_history.history_order_columns", return_value=None), \
             patch("store.product_display.product_display_names", return_value={}), \
             patch("store.catalog_history.CATALOG_CACHE_TTL_S", 0):
            snapshot = cart_snapshot(self.cart.pk)
        self.assertEqual(snapshot["total"], 256.84)
        self.read_clock.assert_not_called()
