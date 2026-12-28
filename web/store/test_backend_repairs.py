"""Regression coverage for transport failures, point-in-time cards and completed purchase retries.

Redis cases require an explicitly designated disposable DJANGO_REPAIR_REDIS_URL.
Never set it to a shared or production Redis instance.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event
from time import monotonic
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4
import json
import os
import tempfile

from django.db import InterfaceError, connection
from django.http import JsonResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from kafka.errors import KafkaTimeoutError
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from . import catalog_history, db_retry, purchase, screen_events, views
from .models import Cart, CartAction, CartLine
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
        from .management.commands.run_cart_worker import run_worker
        stop = Mock()
        stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as drain_dir, \
                patch("store.management.commands.run_cart_worker.run_db_retry",
                      side_effect=[InterfaceError("closed cursor"), KeyboardInterrupt]) as run:
            with self.assertRaises(KeyboardInterrupt):
                run_worker(stop, Path(drain_dir), Mock(), Mock())
        self.assertEqual(run.call_count, 2)
        stop.wait.assert_called_once_with(1)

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
                patch("store.storefront.catalog_categories", return_value=[("electronics", "전자제품")]), \
                patch("store.storefront.cards_for_product_ids", return_value={"1004856": card()}), \
                patch("store.storefront.cart_snapshot", return_value=empty), \
                patch("store.storefront.history_order_columns", return_value=None):
            detail = self.client.get("/store/products/1004856/?at=2019-11-01T00:00:00Z")
            cart = self.client.get("/store/cart/?at=2019-11-01T00:00:00Z")
        self.assertNotContains(detail, "data-buy-product=")
        self.assertContains(detail, '<a class="buy-now-link" href="/store/products/1004856/">현재 상품 정보로 이동</a>', html=True)
        self.assertNotContains(cart, "data-buy-cart")
        self.assertContains(detail, 'data-purchase-url="/api/behavior/purchase/"')
        self.assertContains(cart, 'data-purchase-url="/api/behavior/purchase/"')
        self.assertContains(cart, '<a class="back-link" href="/store/cart/">현재 장바구니로 이동</a>', html=True)
        with patch.object(screen_events, "admit_behavior") as admit:
            response = self.client.post("/api/behavior/purchase/?at=2019-11-01T00:00:00Z", {}, content_type="application/json")
        self.assertEqual(response.status_code, 409)
        admit.assert_not_called()

    def test_coupon_wait_budget_exceeds_internal_api_budget(self):
        from django.conf import settings
        from . import screen_reflection
        fields = {"raw_session_id": "web-" + str(uuid4()), "pending": False, "last_action_position": None}
        request = RequestFactory().post("/api/screen/coupon/", HTTP_X_RECOMMENDATION_CONTEXT="fixture")
        def grant(owner, run, sid, at, claim):
            return SimpleNamespace(prediction_id=claim())

        with patch.object(screen_reflection, "read_clock", return_value=SimpleNamespace(at=datetime.now(timezone.utc))), \
                patch.object(screen_reflection.coupon_wallet, "issue", side_effect=grant), \
                patch.object(screen_reflection, "_page", return_value=fields), \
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
class PurchaseRetryRepairTests(TransactionTestCase):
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

    def clear_purchase_cache(self):
        keys = list(self.store.scan_iter(match=f"web:purchase:{{{self.guest}}}:*"))
        keys += list(self.store.scan_iter(match=f"web:view:{self.payload['raw_session_id']}:*"))
        if keys:
            self.store.delete(*keys)

    def assert_completed_message(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {
            "code": "purchase_completed", "checkout_id": self.payload["checkout_id"],
            "message": "구매는 완료되었습니다.",
        })

    def assert_single_purchase(self):
        self.cart.refresh_from_db()
        self.assertEqual(self.cart.revision, 2)
        self.assertFalse(CartLine.objects.filter(cart=self.cart).exists())
        rows = list(CartAction.objects.filter(cart=self.cart, action_type="purchase").values_list(
            "event_id", "product_id", "quantity_delta", "target_quantity",
        ))
        self.assertEqual([(str(event), pid, delta, target) for event, pid, delta, target in rows],
                         [(self.payload["items"][0]["event_id"][4:], 1004856, -2, 2)])

    def test_transient_redis_failure_retries_writes_without_resending_kafka(self):
        original = self.store.eval
        scripts = (screen_events.PIN_MESSAGE, screen_events.SAVE_ACK, purchase.SAVE_ITEM_ACK,
                   purchase.MARK_PURCHASE, purchase.FINISH)
        writes = {}

        def interrupt(script, *args):
            if script in scripts:
                writes[script] = writes.get(script, 0) + 1
                if writes[script] == 1:
                    original(script, *args)
                    raise RedisConnectionError("reply lost")
            return original(script, *args)
        with patch.object(self.store, "eval", side_effect=interrupt):
            self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(writes, {script: 2 for script in scripts})
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_transient_ack_store_interruption_before_write_recovers_locally(self):
        original = self.store.eval
        def interrupt(script, *args):
            if script == screen_events.SAVE_ACK and not getattr(interrupt, "failed", False):
                interrupt.failed = True
                raise RedisConnectionError("before write")
            return original(script, *args)
        with patch.object(self.store, "eval", side_effect=interrupt):
            self.assertEqual(self.publish().status_code, 200)
        self.assertTrue(interrupt.failed)
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_expired_cart_lease_reuses_original_checkout_wire_after_manual_retry(self):
        with patch.object(screen_events, "behavior_producer", return_value=SimpleNamespace(
                send=lambda *a, **kw: SimpleNamespace(get=Mock(side_effect=KafkaTimeoutError("lost"))))):
            self.assertEqual(self.publish().status_code, 503)
        frozen = json.loads(self.store.hget(self.group, "bundle"))["items"][0]["wire"]
        item = self.payload["items"][0]
        key = f"web:view:{self.payload['raw_session_id']}:{item['event_id']}"
        active = f"web:purchase:{{{self.guest}}}:active"
        self.assertGreater(self.store.ttl(self.group), self.store.ttl(key) + 600)
        self.assertLessEqual(self.store.ttl(active), screen_events.RETRY_SECONDS)
        self.store.delete(active, key)
        later = ReplayClock("replaying", self.clock.run_id, self.clock.at + timedelta(minutes=101))
        with patch.object(purchase, "cards_for_product_ids", side_effect=AssertionError("refreeze")):
            self.assertEqual(self.publish(clock=later).status_code, 200)
        self.assertEqual(self.sent, [json.loads(frozen)])
        self.assert_single_purchase()

    def test_group_outlives_lock_without_conflicting_with_remaining_wire(self):
        with patch.object(purchase, "apply_purchase", side_effect=InterfaceError("connection lost")):
            self.assertEqual(self.publish().status_code, 503)
        self.store.delete(f"web:purchase:{{{self.guest}}}:active")
        newer = ReplayClock("replaying", self.clock.run_id, self.clock.at + timedelta(minutes=101))
        self.assertEqual(self.publish(clock=newer).status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_lost_cart_lock_cannot_overwrite_intervening_edits(self):
        with patch.object(purchase, "apply_purchase", side_effect=InterfaceError("connection lost")):
            self.assertEqual(self.publish().status_code, 503)
        self.store.delete(f"web:purchase:{{{self.guest}}}:active")
        Cart.objects.filter(pk=self.guest).update(revision=2)
        self.assertEqual(self.publish().status_code, 409)
        self.assertFalse(CartAction.objects.filter(cart=self.cart, action_type="purchase").exists())

    def test_busy_item_in_batch_does_not_partially_lock_other_items(self):
        for i in range(1, purchase.BATCH_MIN_ITEMS):
            pid = 1004856 + i
            CartLine.objects.create(cart=self.cart, product_id=pid, quantity=1)
            self.payload["items"].append({"event_id": "web:" + str(uuid4()), "product_id": str(pid),
                                          "quantity": 1, "sequence": i + 1})
        raw = self.payload["raw_session_id"]
        keys = [f"web:view:{raw}:{item['event_id']}" for item in self.payload["items"]]
        seconds, _ = self.store.time()
        self.store.hset(keys[-1], mapping={"owner": "other", "lease_until": (seconds + 60) * 1000})
        self.store.expire(keys[-1], 60)
        self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.exists(*keys[:-1]), 0)
        self.assertEqual(self.store.hget(keys[-1], "owner"), "other")
        self.assertFalse(CartAction.objects.filter(cart=self.cart, action_type="purchase").exists())
        self.store.hset(keys[-1], "lease_until", "0")
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), purchase.BATCH_MIN_ITEMS)
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(),
                         purchase.BATCH_MIN_ITEMS)

    def test_bulk_retry_preserves_order_and_contiguous_ack_prefix(self):
        for i in range(1, 40):
            pid = 1004856 + i
            CartLine.objects.create(cart=self.cart, product_id=pid, quantity=1)
            self.payload["items"].append({"event_id": "web:" + str(uuid4()), "product_id": str(pid),
                                         "quantity": 1, "sequence": i + 1})
        def delayed(topic, **kw):
            future = self.send(topic, **kw)
            if json.loads(kw["value"])["sequence"] == 4:
                return SimpleNamespace(get=Mock(side_effect=KafkaTimeoutError("unknown ACK")))
            return future
        with patch.object(screen_events, "behavior_producer", return_value=SimpleNamespace(send=delayed)):
            first = self.publish()
        self.assertEqual(first.status_code, 503)
        self.assertEqual(json.loads(first.content)["acknowledged"], 3)
        self.assertEqual(CartLine.objects.filter(cart=self.cart).count(), 40)
        self.assertFalse(CartAction.objects.filter(cart=self.cart, action_type="purchase").exists())
        for item in self.payload["items"][3:32]:
            self.store.hset(f"web:view:{self.payload['raw_session_id']}:{item['event_id']}", "lease_until", "0")
        response = self.publish()
        self.assertEqual(response.status_code, 200)
        receipts = json.loads(response.content)["receipts"]
        self.assertEqual([r["sequence"] for r in receipts], list(range(1, 41)))
        offsets = [r["offset"] for r in receipts]
        self.assertEqual(offsets, sorted(set(offsets)))
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(), 40)
        self.assertEqual(self.sent[:3], [m for m in self.sent if m["sequence"] < 4])
        self.assertEqual(self.sent[3:32], self.sent[32:61])
        self.assertFalse(CartLine.objects.filter(cart=self.cart).exists())
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 69)

    def test_redis_loss_after_cart_commit_confirms_without_receipt_or_republish(self):
        original = self.store.eval
        def fail(script, *args):
            if script == purchase.FINISH:
                self.store.delete(self.group)
                raise RedisConnectionError("lost receipt after real DB commit")
            return original(script, *args)
        with patch.object(self.store, "eval", side_effect=fail):
            self.assertEqual(self.publish().status_code, 503)
        self.assert_single_purchase()
        self.clear_purchase_cache()
        # The cart revision and catalogue can change after the successful commit.
        with patch.object(purchase, "cards_for_product_ids", side_effect=AssertionError("completed retry must not query catalogue")):
            self.assert_completed_message(self.publish())
            self.assert_completed_message(self.publish())
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()
        self.assertFalse(self.store.exists(self.group))
        self.assertIsNone(purchase.load_receipt(self.guest, self.payload["raw_session_id"], self.payload["checkout_id"]))
        changed = {**self.payload, "items": [{**self.payload["items"][0], "quantity": 1}]}
        self.assertEqual(self.publish(changed).status_code, 409)
        self.assertEqual(len(self.sent), 1)

    def test_db_failure_rolls_back_cart_then_saved_ack_is_reused(self):
        with patch.object(Cart, "save", side_effect=InterfaceError("cart save interrupted")), \
                patch.object(db_retry, "sleep"):
            self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(CartLine.objects.get(cart=self.cart).quantity, 2)
        self.assertFalse(CartAction.objects.filter(cart=self.cart, action_type="purchase").exists())
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assert_single_purchase()

    def test_partial_existing_purchase_actions_are_rejected_before_revision_and_catalogue(self):
        item = self.payload["items"][0]
        CartAction.objects.create(cart=self.cart, event_id=item["event_id"][4:], action_type="purchase",
                                  product_id=int(item["product_id"]), quantity_delta=-2, target_quantity=2)
        second = {"event_id": "web:" + str(uuid4()), "sequence": 2, "product_id": "1004767", "quantity": 1}
        self.payload["items"].append(second)
        self.payload["cart_revision"] = 0
        with patch.object(purchase, "cards_for_product_ids", side_effect=AssertionError("conflict must not query catalogue")):
            self.assertEqual(self.publish().status_code, 409)
        self.assertFalse(self.sent)
        self.assertEqual(CartLine.objects.get(cart=self.cart).quantity, 2)
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(), 1)
        self.assertFalse(self.store.exists(self.group))

    def test_existing_action_kind_product_and_quantity_must_all_match(self):
        item = self.payload["items"][0]
        cases = (("purchase", 1004767, 2), ("purchase", 1004856, 1),
                 ("update", 1004856, 2), ("add", 1004856, None))
        for kind, pid, target in cases:
            with self.subTest(kind=kind, product=pid, quantity=target):
                action = CartAction.objects.create(cart=self.cart, event_id=item["event_id"][4:],
                                                  action_type=kind, product_id=pid,
                                                  quantity_delta=0, target_quantity=target)
                try:
                    with patch.object(purchase, "cards_for_product_ids", side_effect=AssertionError("conflict must not query catalogue")):
                        self.assertEqual(self.publish().status_code, 409)
                    self.assertFalse(self.sent)
                    self.assertEqual(CartLine.objects.get(cart=self.cart).quantity, 2)
                    self.assertFalse(self.store.exists(self.group))
                finally:
                    action.delete()

    def test_concurrent_retries_after_redis_loss_only_confirm_one_committed_purchase(self):
        self.assertEqual(self.publish().status_code, 200)
        self.clear_purchase_cache()
        ready = Barrier(2)
        def invoke():
            try:
                ready.wait(timeout=3)
                return self.publish()
            finally:
                connection.close()
        with patch.object(purchase, "cards_for_product_ids", side_effect=AssertionError("completed retry must not query catalogue")), \
                ThreadPoolExecutor(max_workers=2) as workers:
            pending = [workers.submit(invoke) for _ in range(2)]
            responses = [future.result(timeout=5) for future in pending]
        for response in responses:
            self.assert_completed_message(response)
        self.assert_single_purchase()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.store.exists(self.group))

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
        trace = {"stage": "purchase", "started": screen_events.perf_counter()}
        token = screen_events._progress.set(trace)
        try:
            with patch.object(screen_events, "behavior_producer", return_value=SimpleNamespace(send=fail_second)):
                with self.assertLogs("store.screen_events", level="WARNING") as logs:
                    first = self.publish()
        finally:
            screen_events._progress.reset(token)
        line, = logs.output
        for field in ("status=503 kind=purchase stage=kafka_ack reason=kafka error=KafkaTimeoutError",
                      "checkout_id=" + self.payload["checkout_id"], "acknowledged=1 total=2"):
            self.assertIn(field, line)
        self.assertNotIn(self.payload["raw_session_id"], line)
        self.assertNotIn("uncertain second ACK", line)
        self.assertEqual(first.status_code, 503)
        self.assertEqual(json.loads(first.content)["acknowledged"], 1)
        self.assertEqual(CartLine.objects.filter(cart=self.cart).count(), 2)
        self.assertFalse(CartAction.objects.filter(cart=self.cart, action_type="purchase").exists())
        # Advance only this failed event's ownership lease, preserving the first ACK.
        key = f"web:view:{self.payload['raw_session_id']}:{second['event_id']}"
        self.store.hset(key, "lease_until", "0")
        self.assertEqual(self.publish().status_code, 200)
        self.assertEqual([message["sequence"] for message in self.sent], [1, 2, 2])
        self.assertEqual(CartAction.objects.filter(cart=self.cart, action_type="purchase").count(), 2)

    def test_all_acked_retry_after_run_change_keeps_original_marker_scope(self):
        with patch.object(purchase, "apply_purchase", side_effect=InterfaceError("database temporarily unavailable")):
            self.assertEqual(self.publish().status_code, 503)
        changed = ReplayClock("replaying", "later-run", self.clock.at)
        self.assertEqual(self.publish(clock=changed).status_code, 200)
        raw = self.payload["raw_session_id"]
        self.assertEqual(json.loads(self.store.get(purchase.purchase_marker(raw, self.clock.run_id))),
                         {"run_id": self.clock.run_id, "partition": 0, "offset": 1})
        self.assertIsNone(self.store.get(purchase.purchase_marker(raw, changed.run_id)))
        self.assertEqual(json.loads(self.store.hget(self.group, "completed"))["replay_run_id"], self.clock.run_id)
        self.assertEqual(len(self.sent), 1)

    def test_rejection_after_a_committed_purchase_does_not_remove_its_result(self):
        self.assertEqual(self.publish().status_code, 200)
        receipt = json.loads(self.store.hget(self.group, "completed"))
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
        self.assert_single_purchase()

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


    def test_completed_retry_preserves_checkpoint_for_new_session_in_same_run(self):
        from . import screen_reflection
        self.assertEqual(self.publish().status_code, 200)
        raw = self.payload["raw_session_id"]
        self.store.delete(self.group)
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
        # Completion-only retries cannot overwrite a more recent purchase position.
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
