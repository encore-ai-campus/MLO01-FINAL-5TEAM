"""Regression coverage for transport failures, point-in-time cards and durable purchases.

Redis cases require an explicitly designated disposable DJANGO_REPAIR_REDIS_URL.
Never set it to a shared or production Redis instance.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4
import json
import os

from django.db import InterfaceError, connection
from django.http import JsonResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from kafka.errors import KafkaTimeoutError
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from . import catalog_history, db_retry, purchase, screen_events, views
from .models import Cart, CartAction, CartLine, PurchaseReceipt
from .replay_clock import ReplayClock


def card(pid="1004856"):
    return {"id": pid, "historical": True, "category": "electronics", "category_display": "전자제품",
            "category_id": "1", "category_code": "electronics", "brand": "sample",
            "brand_display": "sample", "label": "sample", "price": 10.0,
            "source_price": 10.0, "price_unit": ""}


class RepairBoundariesTests(SimpleTestCase):
    def test_interface_error_retries_and_http_errors_remain_503(self):
        operation = Mock(side_effect=[InterfaceError("closed cursor"), "recovered"])
        with patch.object(db_retry.connection, "close") as close, patch.object(db_retry, "sleep"):
            self.assertEqual(db_retry.run_db_retry(operation), "recovered")
        self.assertEqual(operation.call_count, 2)
        close.assert_called_once()
        with patch.object(views, "cart_snapshot", side_effect=InterfaceError("closed cursor")):
            self.assertEqual(self.client.get("/api/cart/").status_code, 503)
        from .management.commands.run_cart_worker import Command
        with patch("store.management.commands.run_cart_worker.run_db_retry",
                   side_effect=[InterfaceError("closed cursor"), KeyboardInterrupt]) as run, \
                patch("store.management.commands.run_cart_worker.time.sleep"):
            with self.assertRaises(KeyboardInterrupt):
                Command().handle(restore=False, once=False)
        self.assertEqual(run.call_count, 2)

    @override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    def test_trusted_https_proxy_accepts_csrf_but_cross_origin_does_not(self):
        client = Client(enforce_csrf_checks=True)
        with patch.object(views, "cart_snapshot", return_value=views.summarize_lines([])):
            client.get("/api/cart/")
        headers = {"HTTP_X_CSRFTOKEN": client.cookies["local_cart_csrf"].value,
                   "HTTP_HOST": "testserver", "HTTP_X_FORWARDED_PROTO": "https", "HTTP_ORIGIN": "https://testserver"}
        with patch.object(views, "mutate_cart", return_value=JsonResponse({"ok": True})):
            self.assertEqual(client.post("/api/cart/clear/", **headers).status_code, 200)
            headers["HTTP_ORIGIN"] = "https://untrusted.example"
            self.assertEqual(client.post("/api/cart/clear/", **headers).status_code, 403)

    def test_history_pages_remove_purchase_controls_and_server_rejects_purchase(self):
        empty = views.summarize_lines([])
        with patch("store.storefront.catalog_time", return_value=datetime(2019, 11, 1, tzinfo=timezone.utc)), \
                patch("store.storefront.cards_for_product_ids", return_value={"1004856": card()}), \
                patch("store.storefront.cart_snapshot", return_value=empty), \
                patch("store.storefront.history_order_columns", return_value=None):
            detail = self.client.get("/store/products/1004856/?at=2019-11-01T00:00:00Z")
            cart = self.client.get("/store/cart/?at=2019-11-01T00:00:00Z")
        self.assertNotContains(detail, "data-buy-product=")
        self.assertContains(detail, 'href="/store/products/1004856/"')
        self.assertNotContains(cart, "data-buy-cart")
        self.assertContains(cart, 'href="/store/cart/"')
        with patch.object(screen_events, "admit_behavior") as admit:
            response = self.client.post("/api/behavior/purchase/?at=2019-11-01T00:00:00Z", {}, content_type="application/json")
        self.assertEqual(response.status_code, 409)
        admit.assert_not_called()

    def test_coupon_wait_budget_exceeds_internal_api_budget(self):
        from django.conf import settings
        from . import screen_reflection
        fields = {"raw_session_id": "web-" + str(uuid4()), "pending": False, "last_action_position": None}
        request = RequestFactory().post("/api/screen/coupon/", HTTP_X_RECOMMENDATION_CONTEXT="fixture")
        with patch.object(screen_reflection, "_page", return_value=fields), \
                patch.object(screen_reflection, "_clock_and_query", return_value={**fields, "replay_run_id": "run"}), \
                patch.object(screen_reflection, "_marker_clear", return_value=True), \
                patch.object(screen_reflection.signing, "loads", return_value=["run", "writer", "session"]), \
                patch.object(screen_reflection, "internal_request", return_value={"prediction_id": "prediction"}) as call:
            response = screen_reflection.coupon(request)
        self.assertEqual(json.loads(response.content)["prediction_id"], "prediction")
        self.assertGreater(call.call_args.kwargs["timeout"], settings.REC_REQUEST_TIMEOUT_S)


class CatalogCacheRepairTests(TestCase):
    def test_two_live_bucket_instants_do_not_share_future_price(self):
        base = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""CREATE TABLE IF NOT EXISTS catalog.product_history (
                product_id bigint, category_code text, category_id bigint, brand text,
                price double precision, observed_at timestamptz, source text, event_seq bigint)""")
            cursor.executemany("INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [
                (880000001, "electronics", 1, "before", 10, base, "repair", 1),
                (880000001, "electronics", 1, "after", 90, base + timedelta(seconds=2), "repair", 2),
            ])
        catalog_history._CARDS_CACHE.clear()
        catalog_history._COLUMNS_CACHE.clear()
        self.addCleanup(catalog_history._CARDS_CACHE.clear)
        self.addCleanup(catalog_history._COLUMNS_CACHE.clear)
        with patch.object(catalog_history.time, "time", return_value=(base + timedelta(seconds=4)).timestamp()):
            newer = catalog_history.cards_for_product_ids(base + timedelta(seconds=3), [880000001])
            older = catalog_history.cards_for_product_ids(base + timedelta(seconds=1), [880000001])
        self.assertEqual(newer["880000001"]["price"], 90)
        self.assertEqual(older["880000001"]["price"], 10)


class CartDatabaseRepairTests(TransactionTestCase):
    def test_read_only_snapshot_reconnects_before_returning(self):
        cart = Cart.objects.create()
        self.addCleanup(lambda: Cart.objects.filter(pk=cart.pk).delete())
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            before = cursor.fetchone()[0]
            cursor.execute("SET default_transaction_read_only=on")
        self.addCleanup(connection.close)
        result = views.cart_snapshot(cart.pk)
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            after = cursor.fetchone()[0]
        self.assertEqual(result["quantity"], 0)
        self.assertNotEqual(before, after)

    def test_cart_limit_rejects_new_product_but_accepts_existing_product(self):
        cart = Cart.objects.create()
        self.addCleanup(lambda: Cart.objects.filter(pk=cart.pk).delete())
        CartLine.objects.bulk_create([CartLine(cart=cart, product_id=pid) for pid in range(1000, 1200)])
        def request(pid):
            req = RequestFactory().post("/api/cart/add/", {"event_id": str(uuid4()), "product_id": str(pid)}, content_type="application/json")
            req.session = {"guest_id": str(cart.pk)}
            return req
        with patch.object(views, "catalog_time", return_value=datetime(2019, 11, 1, tzinfo=timezone.utc)), \
                patch.object(views, "cards_for_product_ids", side_effect=lambda at, ids: {str(pid): card(str(pid)) for pid in ids}):
            rejected = views.cart_add(request(1200))
            accepted = views.cart_add(request(1000))
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(CartLine.objects.filter(cart=cart).count(), 200)
        self.assertEqual(CartLine.objects.get(cart=cart, product_id=1000).quantity, 2)


@skipUnless(os.getenv("DJANGO_REPAIR_REDIS_URL"), "Requires a disposable explicitly designated Redis")
class DurablePurchaseRepairTests(TransactionTestCase):
    def setUp(self):
        self.store = Redis.from_url(os.environ["DJANGO_REPAIR_REDIS_URL"], decode_responses=True)
        self.clock = ReplayClock("replaying", "repair-" + uuid4().hex, datetime(2019, 11, 3, tzinfo=timezone.utc))
        self.guest = uuid4()
        self.cart = Cart.objects.create(pk=self.guest, revision=1)
        CartLine.objects.create(cart=self.cart, product_id=1004856, quantity=2)
        CartAction.objects.create(cart=self.cart, event_id=uuid4(), action_type="add", product_id=1004856, quantity_delta=2)
        self.payload = {"checkout_id": str(uuid4()), "raw_session_id": "web-" + str(uuid4()), "mode": "cart", "cart_revision": 1,
                        "items": [{"event_id": "web:" + str(uuid4()), "sequence": 1, "product_id": "1004856", "quantity": 2}]}
        self.group = purchase.checkout_key(self.guest, self.payload["raw_session_id"], self.payload["checkout_id"])
        self.sent = []
        self.enterContext(patch.object(purchase, "cards_for_product_ids", side_effect=lambda at, ids: {pid: card(pid) for pid in ids}))
        producer = SimpleNamespace(send=self.send)
        self.enterContext(patch.object(screen_events, "behavior_producer", return_value=producer))
        self.enterContext(patch.object(purchase, "redis_client", return_value=self.store))

    def tearDown(self):
        keys = list(self.store.scan_iter(match=f"web:purchase:{{{self.guest}}}:*"))
        keys += list(self.store.scan_iter(match=f"web:view:{self.payload['raw_session_id']}:*"))
        keys += list(self.store.scan_iter(match=f"web:purchased:*:{self.payload['raw_session_id']}"))
        if keys:
            self.store.delete(*keys)
        self.store.close()
        Cart.objects.filter(pk=self.guest).delete()

    def send(self, topic, *, key, value):
        self.sent.append(json.loads(value))
        record = SimpleNamespace(topic=topic, partition=0, offset=len(self.sent))
        return SimpleNamespace(get=lambda timeout: record)

    def publish(self, payload=None, clock=None):
        clock = clock or self.clock
        return purchase.publish_purchase(payload or self.payload, None, self.guest, clock,
                                         clock.behavior_topic, self.store, monotonic() + 10)

    def test_redis_loss_after_cart_commit_recovers_original_receipt_without_republish(self):
        original = self.store.eval
        def fail(script, *args):
            if script == purchase.FINISH:
                self.store.delete(self.group)
                raise RedisConnectionError("lost receipt after real DB commit")
            return original(script, *args)
        with patch.object(self.store, "eval", side_effect=fail):
            self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(PurchaseReceipt.objects.filter(cart=self.cart).count(), 1)
        self.assertFalse(CartLine.objects.filter(cart=self.cart).exists())
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(), 1)
        self.assertTrue(self.store.hget(self.group, "completed"))
        self.assertFalse(self.store.exists(f"web:purchase:{{{self.guest}}}:active"))
        self.store.delete(self.group)
        loaded = purchase.load_receipt(self.guest, self.payload["raw_session_id"], self.payload["checkout_id"])
        self.assertEqual(loaded["items"][0]["price"], 10)
        self.assertIsNone(purchase.load_receipt(self.guest, "web-" + str(uuid4()), self.payload["checkout_id"]))
        changed = {**self.payload, "items": [{**self.payload["items"][0], "quantity": 1}]}
        self.assertEqual(self.publish(changed).status_code, 409)

    def test_db_failure_rolls_back_cart_and_receipt_then_saved_ack_is_reused(self):
        with patch.object(PurchaseReceipt.objects, "get_or_create", side_effect=InterfaceError("receipt insert interrupted")), \
                patch.object(db_retry, "sleep"):
            self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(CartLine.objects.get(cart=self.cart).quantity, 2)
        self.assertFalse(PurchaseReceipt.objects.filter(cart=self.cart).exists())
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(PurchaseReceipt.objects.filter(cart=self.cart).count(), 1)

    def test_partial_ack_retry_keeps_first_ack_and_applies_the_complete_cart_once(self):
        CartLine.objects.create(cart=self.cart, product_id=1004767, quantity=1)
        second = {"event_id": "web:" + str(uuid4()), "sequence": 2, "product_id": "1004767", "quantity": 1}
        self.payload["items"].append(second)
        original = self.send
        def fail_second(topic, **kwargs):
            delivery = original(topic, **kwargs)
            if json.loads(kwargs["value"])["sequence"] == 2:
                return SimpleNamespace(get=Mock(side_effect=KafkaTimeoutError("uncertain second ACK")))
            return delivery
        with patch.object(screen_events, "behavior_producer", return_value=SimpleNamespace(send=fail_second)):
            first = self.publish()
        self.assertEqual(first.status_code, 503)
        self.assertEqual(json.loads(first.content)["acknowledged"], 1)
        self.assertEqual(CartLine.objects.filter(cart=self.cart).count(), 2)
        self.assertFalse(PurchaseReceipt.objects.filter(cart=self.cart).exists())
        # Advance only this failed event's ownership lease, preserving the first ACK.
        key = f"web:view:{self.payload['raw_session_id']}:{second['event_id']}"
        self.store.hset(key, "lease_until", "0")
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual([message["sequence"] for message in self.sent], [1, 2, 2])
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(), 2)
        self.assertEqual(PurchaseReceipt.objects.filter(cart=self.cart).count(), 1)

    def test_all_acked_retry_after_run_change_keeps_original_marker_scope(self):
        with patch.object(purchase, "apply_purchase", side_effect=InterfaceError("database temporarily unavailable")):
            self.assertEqual(self.publish().status_code, 503)
        changed = ReplayClock("replaying", "later-run", self.clock.at)
        self.assertEqual(self.publish(clock=changed).status_code, 200)
        raw = self.payload["raw_session_id"]
        self.assertEqual(json.loads(self.store.get(purchase.purchase_marker(raw, self.clock.run_id))),
                         {"run_id": self.clock.run_id, "partition": 0, "offset": 1})
        self.assertIsNone(self.store.get(purchase.purchase_marker(raw, changed.run_id)))
        self.assertEqual(PurchaseReceipt.objects.get(cart=self.cart).receipt["replay_run_id"], self.clock.run_id)
        self.assertEqual(len(self.sent), 1)

    def test_rejection_after_a_committed_purchase_does_not_remove_its_result(self):
        self.assertEqual(self.publish().status_code, 200)
        receipt = PurchaseReceipt.objects.get(cart=self.cart).receipt
        active = f"web:purchase:{{{self.guest}}}:active"
        self.store.set(active, "new-checkout-owner")
        purchase.reject_purchase(self.guest, self.payload["items"], self.store, self.group, active,
                                 receipt["reservation_token"], "late conflict", 409, monotonic() + 5)
        self.assertEqual(self.store.get(active), "new-checkout-owner")
        self.assertIsNone(self.store.hget(self.group, "rejected"))
        self.assertEqual(self.publish().status_code, 200)

    def test_concurrent_same_checkout_applies_only_one_purchase(self):
        entered, release = Event(), Event()
        original = self.send
        def delayed(*args, **kwargs):
            record = original(*args, **kwargs)
            def get(timeout):
                entered.set()
                if not release.wait(5):
                    raise KafkaTimeoutError("test release missing")
                return record.get(timeout)
            return SimpleNamespace(get=get)
        def invoke():
            try:
                return self.publish()
            finally:
                connection.close()
        with patch.object(screen_events, "behavior_producer", return_value=SimpleNamespace(send=delayed)), \
                ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(invoke)
            self.assertTrue(entered.wait(3))
            second = workers.submit(invoke).result(timeout=3)
            release.set()
            completed = first.result(timeout=3)
        self.assertEqual(second.status_code, 503)
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(PurchaseReceipt.objects.filter(cart=self.cart).count(), 1)

    def test_terminal_run_change_releases_only_own_active_reservation(self):
        failed = SimpleNamespace(send=lambda *a, **k: SimpleNamespace(get=Mock(side_effect=KafkaTimeoutError("unknown ACK"))))
        with patch.object(screen_events, "behavior_producer", return_value=failed):
            self.assertEqual(self.publish().status_code, 503)
        changed_clock = ReplayClock("replaying", "another-run", self.clock.at)
        self.assertEqual(self.publish(clock=changed_clock).status_code, 409)
        active = f"web:purchase:{{{self.guest}}}:active"
        self.assertFalse(self.store.exists(active))
        self.assertEqual(self.publish(clock=changed_clock).status_code, 409)
        self.assertFalse(self.store.exists(active))
        new_payload = {**self.payload, "checkout_id": str(uuid4()), "items": [{**self.payload["items"][0], "event_id": "web:" + str(uuid4()), "sequence": 2}]}
        self.assertEqual(self.publish(new_payload, changed_clock).status_code, 200)

    def test_purchase_markers_are_scoped_to_original_replay_and_live(self):
        self.assertEqual(self.publish().status_code, 200)
        raw = self.payload["raw_session_id"]
        self.assertEqual(json.loads(self.store.get(purchase.purchase_marker(raw, self.clock.run_id))),
                         {"run_id": self.clock.run_id, "partition": 0, "offset": 1})
        self.assertIsNone(self.store.get(purchase.purchase_marker(raw, "different-run")))
        self.assertIsNone(self.store.get(purchase.purchase_marker(raw)))
        from .screen_reflection import _marker_clear
        with patch("store.screen_reflection.redis_client", return_value=self.store):
            query = {"raw_session_id": raw, "replay_run_id": self.clock.run_id}
            self.assertTrue(_marker_clear(query))
            self.assertEqual(query["last_purchase_position"], {"run_id": self.clock.run_id, "partition": 0, "offset": 1})
            self.assertTrue(_marker_clear({"raw_session_id": raw, "replay_run_id": "different-run"}))


    def test_restored_old_purchase_checkpoint_does_not_block_new_session_in_same_run(self):
        from . import screen_reflection
        self.assertEqual(self.publish().status_code, 200)
        raw = self.payload["raw_session_id"]
        self.store.delete(self.group, purchase.purchase_marker(raw, self.clock.run_id))
        later = ReplayClock("replaying", self.clock.run_id, self.clock.at + timedelta(minutes=31))
        self.assertEqual(self.publish(clock=later).status_code, 200)
        self.assertEqual(len(self.sent), 1)
        fields = {"raw_session_id": raw, "pending": False,
                  "last_action_position": {"run_id": self.clock.run_id, "partition": 0, "offset": 2}}
        def current_session(path, request_id, query, **kwargs):
            self.assertEqual(query["last_purchase_position"], {"run_id": self.clock.run_id, "partition": 0, "offset": 1})
            return {"status": "applied", "session_id": "new-session", "writer_run_id": self.clock.run_id,
                    "can_check_coupon": True}
        request = RequestFactory().get("/api/screen/reflection/", HTTP_X_RECOMMENDATION_CONTEXT="fixture")
        with patch.object(screen_reflection, "_page", return_value=fields), \
                patch.object(screen_reflection, "read_clock", return_value=later), \
                patch.object(screen_reflection, "redis_client", return_value=self.store), \
                patch.object(screen_reflection, "internal_request", side_effect=current_session):
            response = screen_reflection.reflection(request)
        self.assertIsNotNone(json.loads(response.content)["coupon_token"])
        # Older durable receipt retries cannot overwrite a more recent purchase position.
        newer = {"run_id": self.clock.run_id, "partition": 0, "offset": 10}
        self.store.set(purchase.purchase_marker(raw, self.clock.run_id), json.dumps(newer))
        self.store.delete(self.group)
        self.assertEqual(self.publish(clock=later).status_code, 200)
        self.assertEqual(json.loads(self.store.get(purchase.purchase_marker(raw, self.clock.run_id))), newer)
        # Old or malformed marker formats fail closed rather than authorizing a claim.
        for invalid in ("pending", "1", '{"run_id":null}', '{"run_id":"wrong","partition":0,"offset":1}'):
            self.store.set(purchase.purchase_marker(raw, self.clock.run_id), invalid)
            with patch.object(screen_reflection, "redis_client", return_value=self.store):
                self.assertFalse(screen_reflection._marker_clear({"raw_session_id": raw, "replay_run_id": self.clock.run_id}))
