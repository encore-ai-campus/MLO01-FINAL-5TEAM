import os
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone

from . import test_backend_repairs as repairs
from .test_coupon_wallet import issue


@skipUnless(os.getenv("DJANGO_REPAIR_REDIS_URL"), "requires disposable Redis")
@override_settings(TOSS_ENABLED=True, ALLOWED_HOSTS=["testserver"])
class CheckoutTests(TransactionTestCase):
    tearDown = repairs.PurchaseRetryRepairTests.tearDown
    send = repairs.PurchaseRetryRepairTests.send
    assert_single_purchase = repairs.PurchaseRetryRepairTests.assert_single_purchase

    def setUp(self):
        from . import payments
        repairs.PurchaseRetryRepairTests.setUp(self)
        self.pay = payments
        self.actual_approve = payments.approve
        self.factory = RequestFactory()
        self.key = self.payload["checkout_id"]
        self.owner = "browser:" + self.payload["raw_session_id"]
        self.enterContext(patch.object(payments, "redis_client", return_value=self.store))
        self.confirm = self.enterContext(patch.object(payments, "approve"))
        self.enterContext(patch.object(payments, "credentials", return_value=("test", "stub")))

    def start(self):
        return self.pay.begin(dict(self.payload, _owner=self.owner), self.guest, self.clock, None,
                              self.clock.behavior_topic)

    def callback(self, amount="28000"):
        request = self.factory.post("/", dict(orderId=self.key, paymentKey="example", amount=amount))
        request.session = {"guest_id": str(self.guest)}
        request.COOKIES["web_session_id"] = self.payload["raw_session_id"][4:]
        return self.pay.finish(request, self.key)

    def test_begin_via_web_worker(self):
        import json
        from time import monotonic
        from . import screen_events
        body = dict(self.payload, _owner=self.owner)
        response = screen_events.publish_in_worker("purchase", body, None, self.guest, self.clock,
                                                   self.clock.behavior_topic, self.store, monotonic()+10)
        self.assertEqual(json.loads(response.content), {"payment_url": "/store/payment/"+self.key+"/"})
        self.assertFalse(self.sent)
        self.confirm.assert_not_called()

    def test_callback_without_amount(self):
        self.start()
        self.assertEqual(self.pay.returned(self.page_request(), self.key).status_code, 400)
        self.confirm.assert_not_called()

    def test_foreign_session_cannot_approve(self):
        from django.http import Http404
        self.start()
        req = self.page_request()
        req.COOKIES.clear()
        with self.assertRaises(Http404):
            self.pay.owned(req, self.key)

    def test_amount_tampering(self):
        self.start()
        self.assertEqual(self.callback("1").status_code, 400)
        self.confirm.assert_not_called()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.cart.cartaction_set.filter(action_type="purchase").exists())

    def test_parallel_callbacks(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        self.start()
        ready = Barrier(2)

        def submit():
            try:
                ready.wait(timeout=5)
                return self.callback().status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            codes = [job.result(timeout=15) for job in futures]
        self.assertIn(302, codes)
        self.assertTrue(set(codes) <= {302, 503})
        self.confirm.assert_called_once()
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_double_callback(self):
        self.start()
        self.assertEqual(self.callback().status_code, 302)
        self.assertEqual(self.callback().status_code, 302)
        self.confirm.assert_called_once()
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_back_or_closed_tab_allows_new_checkout(self):
        old = self.start()
        new_id = str(uuid4())
        self.payload["checkout_id"] = new_id
        self.payload["items"][0]["event_id"] = "web:" + str(uuid4())
        new = self.start()
        old.refresh_from_db()
        self.assertEqual(old.status, "superseded")
        self.assertEqual(new.status, "pending")
        self.assertEqual(self.callback().url, "/store/cart/")
        self.confirm.assert_not_called()
        self.assertFalse(self.sent)
        self.key = new_id
        self.assertEqual(self.callback().status_code, 302)
        self.assertEqual(self.callback().status_code, 302)
        self.confirm.assert_called_once()
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_other_owner_cannot_replace_pending_order(self):
        old = self.start()
        self.payload["checkout_id"] = str(uuid4())
        self.owner = "user:12345"
        with self.assertRaises(self.pay.purchase.PurchaseError) as error:
            self.start()
        self.assertEqual(error.exception.status, 409)
        old.refresh_from_db()
        self.assertEqual(old.status, "pending")

    def test_retry_cannot_replace_claimed_order(self):
        old = self.start()
        self.payload["checkout_id"] = str(uuid4())
        for status in ("confirming", "paid"):
            old.status = status
            old.save()
            with self.assertRaises(self.pay.purchase.PurchaseError) as error:
                self.start()
            self.assertEqual(error.exception.status, 409)

    def test_replacement_failure_keeps_previous_pending(self):
        old = self.start()
        self.payload["checkout_id"] = str(uuid4())
        with patch.object(self.pay, "quote", side_effect=ValueError), self.assertRaises(ValueError):
            self.start()
        old.refresh_from_db()
        self.assertEqual(old.status, "pending")

    @override_settings(ALLOWED_HOSTS=["shop.example.test"], SECURE_PROXY_SSL_HEADER=None,
                       PAYMENT_PUBLIC_ORIGIN="https://shop.example.test",
                       CSRF_TRUSTED_ORIGINS=["https://shop.example.test"])
    def test_public_https_return_with_http_upstream(self):
        from django.test import Client
        from django.urls import reverse
        self.start()
        browser = Client(enforce_csrf_checks=True, HTTP_HOST="shop.example.test")
        session = browser.session
        session["guest_id"] = str(self.guest)
        session.save()
        browser.cookies["deskroom_session"] = session.session_key
        browser.cookies["web_session_id"] = self.payload["raw_session_id"][4:]
        window = browser.get(reverse("pay-window", args=[self.key]))
        origin = "https://shop.example.test"
        for name in ("pay-return", "pay-fail"):
            self.assertContains(window, origin + reverse(name, args=[self.key]))
        data = dict(orderId=self.key, paymentKey="test-only", amount=28000)
        callback = browser.get(reverse("pay-return", args=[self.key]), data)
        self.assertEqual(callback.status_code, 200)
        finish = reverse("pay-finish", args=[self.key])
        data["csrfmiddlewaretoken"] = browser.cookies["local_cart_csrf"].value
        self.assertEqual(browser.post(finish, data, HTTP_ORIGIN="https://wrong.example.test").status_code, 403)
        self.confirm.assert_not_called()
        result = browser.post(finish, data, HTTP_ORIGIN=origin)
        self.assertEqual(result.url, reverse("store-complete", args=[self.key]))
        self.assertEqual(browser.get(result.url).status_code, 200)
        self.confirm.assert_called_once()
        self.assert_single_purchase()

    def test_retry_after_broker_error(self):
        from kafka.errors import KafkaTimeoutError
        self.start()
        with patch.object(repairs.screen_events, "behavior_producer", side_effect=KafkaTimeoutError()):
            self.assertEqual(self.callback().status_code, 503)
        self.assertEqual(self.callback().status_code, 302)
        self.confirm.assert_called_once()
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_expiry(self):
        order = self.start()
        order.created_at = timezone.now() - timedelta(minutes=11)
        order.save()
        self.assertEqual(self.callback().url, "/store/cart/")
        self.confirm.assert_not_called()
        self.assertFalse(self.sent)

    @patch.dict(os.environ, TOSS_KRW_PER_USD="1500")
    def test_fixed_exchange_rate_at_checkout(self):
        order = self.start()
        self.assertEqual((order.rate, order.amount), (1400, 28000))
        self.assertContains(self.pay.window(self.page_request(), self.key), "1달러 = 1,400원")

    def test_25h_discount(self):
        issue(self.owner, "long", self.clock.at - timedelta(hours=25), self.clock.run_id)
        self.assertEqual(self.start().amount, 25200)
        self.assertEqual(self.callback("25200").status_code, 302)
        self.assert_single_purchase()

    def page_request(self):
        request = self.factory.get("/", secure=True)
        request.session = {"guest_id": str(self.guest)}
        request.COOKIES["web_session_id"] = self.payload["raw_session_id"][4:]
        return request

    def test_window_urls_and_closure(self):
        order = self.start()
        self.assertEqual(order.rate, 1400)
        response = self.pay.window(self.page_request(), self.key)
        self.assertContains(response, "https://testserver/store/payment/" + self.key + "/return/")
        self.assertContains(response, "https://testserver/store/payment/" + self.key + "/fail/")
        self.assertNotContains(response, "stub")
        self.assertEqual(self.pay.failed(self.page_request(), self.key).url, "/store/cart/")
        self.assertEqual(self.callback().url, "/store/cart/")
        self.confirm.assert_not_called()
        self.assertFalse(self.sent)

    def test_declined_direct(self):
        self.payload.update(mode="direct", cart_revision=None)
        self.payload["items"][0]["quantity"] = 1
        self.start()
        self.confirm.side_effect = self.pay.Declined
        self.assertEqual(self.callback("14000").url, "/store/products/1004856/")
        self.assertFalse(self.sent)

    def test_disabled_does_not_contact_gateway(self):
        with override_settings(TOSS_ENABLED=False):
            self.assertIsNone(self.pay.start_if_enabled(self.payload, self.guest, self.clock, None, None))
            self.assertEqual(repairs.PurchaseRetryRepairTests.publish(self).status_code, 200)
        self.confirm.assert_not_called()
        self.assert_single_purchase()

    def test_same_idempotency_key_on_lost_response(self):
        import json
        self.start()
        self.confirm.side_effect = self.actual_approve
        with patch.object(self.pay, "HTTPSConnection") as client:
            http = client.return_value
            response = http.getresponse.return_value
            response.status = 200
            ok = dict(status="DONE", totalAmount=28000, orderId=self.key, paymentKey="example", currency="KRW")
            response.read.side_effect = [TimeoutError(), json.dumps(ok).encode()]
            self.assertEqual(self.callback().status_code, 503)
            self.assertFalse(self.sent)
            self.assertEqual(self.callback().status_code, 302)
            self.assertEqual([c.args[3]["Idempotency-Key"] for c in http.request.call_args_list],
                             [self.key, self.key])
        self.assert_single_purchase()

    def test_price_missing_skipped(self):
        from uuid import uuid4
        from .models import CartLine
        CartLine.objects.create(cart=self.cart, product_id=1004767, quantity=1)
        self.payload["items"].append(dict(event_id="web:"+str(uuid4()), sequence=2,
                                           product_id="1004767", quantity=1))
        cards = {"1004856": repairs.card(), "1004767": dict(repairs.card("1004767"), price=None)}
        with patch.object(repairs.purchase, "cards_for_product_ids", return_value=cards):
            self.assertEqual(self.start().amount, 28000)
        self.assertEqual(self.callback().status_code, 302)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(CartLine.objects.get(cart=self.cart).product_id, 1004767)

    def test_72h_no_discount(self):
        issue(self.owner, self.key, self.clock.at - timedelta(hours=72), self.clock.run_id)
        self.assertEqual(self.start().amount, 28000)
