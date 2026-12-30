"""Coupon lifetime, ownership and order settlement on isolated PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from types import SimpleNamespace
from time import monotonic
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from django.db import InterfaceError, connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.template.loader import render_to_string

from . import coupon_wallet as wallet
from .models import CouponGrant, CheckoutAmount
from . import test_backend_repairs as repairs


AT = datetime(2019, 11, 1, tzinfo=timezone.utc)


def issue(owner, session="session-a", at=AT, run="r"):
    return wallet.issue(owner, run, session, at, lambda: "pred-" + session)


class WalletTests(TestCase):
    def test_browser_and_account_after_idle(self):
        for pk in (None, 42):
            request = SimpleNamespace(user=SimpleNamespace(is_authenticated=pk is not None, pk=pk))
            owner = wallet.owner_key(request, "web-a")
            grant = issue(owner, str(pk))
            later = AT + timedelta(minutes=31)
            self.assertEqual(wallet.active(owner, "r", later), grant)
            other = wallet.owner_key(request, "web-b")
            self.assertEqual(wallet.active(other, "r", later), grant if pk else None)
            self.assertIsNone(wallet.active(owner, "other", later))
            self.assertIsNone(wallet.active(owner, "r", AT - timedelta(seconds=1)))
            self.assertIsNone(wallet.active(owner, "r", grant.expires_at))
            self.assertIsNone(issue(owner, str(pk), grant.expires_at))

    def test_repeat_probability_does_not_replace_coupon(self):
        grant = issue("account:1")
        claim = Mock(return_value="another")
        for minute, probability in ((1, 0.42), (31, 0.06), (32, 0.18)):
            if not 0.1 <= probability < 0.3:
                self.assertEqual(wallet.active("account:1", "r", AT + timedelta(minutes=minute)), grant)
                continue
            self.assertIsNone(wallet.issue("account:1", "r", str(minute), AT + timedelta(minutes=minute), claim))
        claim.assert_not_called()
        self.assertEqual(CouponGrant.objects.get(), grant)

    def test_no_prediction_and_rounding(self):
        self.assertIsNone(wallet.issue("browser:a", None, "s", AT, lambda: None))
        self.assertFalse(CouponGrant.objects.exists())
        self.assertEqual(wallet.discount(Decimal("10.05"), 10), Decimal("1.01"))


class ConcurrentGrantTests(TransactionTestCase):
    def test_two_sessions_one_owner(self):
        def worker(session):
            try:
                return issue("account:42", session)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            grants = list(pool.map(worker, ("one", "two")))
        self.assertEqual(sum(x is not None for x in grants), 1)
        self.assertEqual(CouponGrant.objects.filter(owner="account:42", session_id__in=("one", "two")).count(), 1)


    def test_two_checkout_transactions_only_one_discount(self):
        grant = issue("account:42", "exclusive")
        def checkout(_):
            try:
                with transaction.atomic():
                    bundle = {
                        "order": {"checkout_id": str(uuid4()), "owner": grant.owner, "run": "r",
                                  "at": (AT + timedelta(minutes=31)).isoformat()},
                        "items": [{"card": {"price": 20}, "quantity": 1}],
                    }
                    return wallet.settle(uuid4(), bundle)["total"]
            finally:
                connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(checkout, range(2))), ["18.00", "20.00"])
        self.assertEqual(CheckoutAmount.objects.filter(coupon=grant).count(), 1)
        self.assertIsNone(issue(grant.owner, "exclusive", AT + timedelta(minutes=32)))


@skipUnless(os.getenv("DJANGO_REPAIR_REDIS_URL"), "Requires isolated Redis")
class CouponPurchaseTests(TransactionTestCase):
    setUp = repairs.PurchaseRetryRepairTests.setUp
    tearDown = repairs.PurchaseRetryRepairTests.tearDown
    send = repairs.PurchaseRetryRepairTests.send
    publish = repairs.PurchaseRetryRepairTests.publish

    assert_single_purchase = repairs.PurchaseRetryRepairTests.assert_single_purchase

    def _retry_after_identity_change(self, *, login, interrupted):
        browser = "browser:" + self.payload["raw_session_id"]
        before, after = (browser, "account:42") if login else ("account:42", browser)
        first = issue(before, str(uuid4()), self.clock.at, self.clock.run_id)
        other = issue(after, str(uuid4()), self.clock.at, self.clock.run_id)

        def submit(owner):
            payload = {**self.payload, "_owner": owner}
            user = None if owner == browser else "web-42"
            return repairs.purchase.publish_purchase(
                payload, user, self.guest, self.clock, self.clock.behavior_topic,
                self.store, monotonic() + 10,
            ).status_code

        if interrupted:
            with patch.object(repairs.purchase, "apply_purchase", side_effect=InterfaceError("connection lost")):
                self.assertEqual(submit(before), 503)
            self.assertFalse(CheckoutAmount.objects.filter(cart_id=self.guest).exists())
        else:
            self.assertEqual(submit(before), 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(submit(after), 200)
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()
        order = CheckoutAmount.objects.get(cart_id=self.guest)
        self.assertEqual((order.coupon_id, order.discount, order.total), (first.pk, 2, 18))
        self.assertEqual(wallet.active(after, self.clock.run_id, self.clock.at), other)

    def test_login_after_cart_503(self):
        self._retry_after_identity_change(login=True, interrupted=True)

    def test_login_expiry_after_cart_503(self):
        self._retry_after_identity_change(login=False, interrupted=True)

    def test_login_after_completion(self):
        self._retry_after_identity_change(login=True, interrupted=False)

    def test_login_expiry_after_completion(self):
        self._retry_after_identity_change(login=False, interrupted=False)

    def test_expired_coupon_no_discount(self):
        owner = "browser:" + self.payload["raw_session_id"]
        issue(owner, "expired", self.clock.at - timedelta(hours=72), self.clock.run_id)
        self.assertEqual(self.publish().status_code, 200)
        order = CheckoutAmount.objects.get(cart_id=self.guest, checkout_id=self.payload["checkout_id"])
        self.assertEqual((order.coupon_id, order.discount, order.total), (None, 0, 20))

    def test_discount_once_after_session_change(self):
        owner = "browser:" + self.payload["raw_session_id"]
        grant = issue(owner, at=self.clock.at - timedelta(minutes=31), run=self.clock.run_id)
        for _ in range(2):
            self.assertEqual(self.publish().status_code, 200)
        order = CheckoutAmount.objects.get(cart_id=self.guest, checkout_id=self.payload["checkout_id"])
        self.assertEqual(order.coupon_id, grant.pk)
        self.assertEqual((order.subtotal, order.discount, order.total), (20, 2, 18))
        self.assertIsNone(wallet.active(owner, self.clock.run_id, self.clock.at))
        receipt = repairs.purchase.load_receipt(self.guest, self.payload["raw_session_id"], self.payload["checkout_id"])
        self.assertEqual(Decimal(receipt["total"]), 18)
        self.assertIn("18.00", render_to_string("store_complete.html", {"receipt": receipt, "default_category_icon": "test.svg"}))
        self.assertEqual(list(wallet.summary(self.clock.run_id)), [("session-a", 1, 1, Decimal("18"))])


class CouponDeadlineTests(SimpleTestCase):
    def test_cart_shows_korean_deadline(self):
        for hour, label in [(16, "01:02"), (15, "00:02")]:
            with self.subTest(hour=hour):
                expiry = datetime(2019, 11, 5, hour, 2, tzinfo=timezone.utc)
                html = render_to_string("store_cart.html", {
                    "cart_unavailable": True,
                    "wallet_coupon": SimpleNamespace(percent=10, expires_at=expiry),
                })
                self.assertIn(f"보유 쿠폰 10% 할인 · 11월 6일 {label}까지 · 구매 시 자동 적용", html)


class CartScreenTests(TestCase):
    def test_anonymous_then_account_on_second_browser(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse
        from .models import UserPrivacy
        from .replay_clock import ReplayClock
        from .screen_events import SESSION_COOKIE

        clock = self.enterContext(patch("store.replay_clock._read_current_clock"))
        clock.return_value = ReplayClock("replaying", "r", AT + timedelta(minutes=31))
        page = reverse("store-cart")
        a, b = Client(), Client()
        self.assertEqual(a.get(page).status_code, 200)
        issue("browser:web-" + a.cookies[SESSION_COOKIE].value)
        self.assertContains(a.get(page), "보유 쿠폰 10% 할인")
        self.assertNotContains(b.get(page), "보유 쿠폰")
        user = get_user_model().objects.create_user(username="coupon-test", password="test-only")
        UserPrivacy.objects.create(user=user, is_analytics_consented=True, consented_at=AT)
        credentials = {"login_id": user.username, "password": "test-only"}
        self.assertEqual(a.post(reverse("store-login"), credentials).status_code, 302)
        self.assertNotContains(a.get(page), "보유 쿠폰")
        grant = issue(f"account:{user.pk}", "two")
        self.assertContains(a.get(page), "보유 쿠폰 10% 할인")
        self.assertEqual(b.post(reverse("store-login"), credentials).status_code, 302)
        self.assertContains(b.get(page), "보유 쿠폰 10% 할인")
        clock.return_value = ReplayClock("replaying", "r", grant.expires_at)
        self.assertNotContains(b.get(page), "보유 쿠폰")
