"""PostgreSQL connections exercise restoration/worker exclusion and lock release."""

from io import StringIO
import os
from queue import Queue
from threading import Barrier, Event, Thread
from unittest import skipUnless
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError, RedisError

from .models import Cart, CartAction, CartLine
from .projection import (ProjectionBusy, apply_to_redis, process_one, redis_keys,
                         restore_redis_from_db, version_key_for)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL transaction advisory locks")
class ProjectionLockTests(TransactionTestCase):
    databases = {"default"}

    def setUp(self):
        self.cart_ids = []
        self.action = self.pending_action()

    def tearDown(self):
        Cart.objects.filter(pk__in=self.cart_ids).delete()
        super().tearDown()

    def pending_action(self):
        cart = Cart.objects.create()
        self.cart_ids.append(cart.pk)
        CartLine.objects.create(cart=cart, product_id=1004856, quantity=1)
        return CartAction.objects.create(
            cart=cart, event_id=uuid4(), action_type="add",
            product_id=1004856, quantity_delta=1,
        )

    @staticmethod
    def background(operation):
        result = Queue()

        def run():
            try:
                result.put(("ok", operation()))
            except BaseException as error:
                result.put(("error", error))
            finally:
                connections.close_all()

        thread = Thread(target=run, daemon=True)
        thread.start()
        return thread, result

    def completed(self, task):
        thread, result = task
        thread.join(5)
        self.assertFalse(thread.is_alive(), "The database operation did not finish")
        state, value = result.get_nowait()
        if state == "error":
            raise value
        return value

    def test_active_worker_rejects_restore_before_touching_redis(self):
        entered, release = Event(), Event()

        def apply(action):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Worker test was not released")
            return timezone.now()

        untouched = MagicMock()
        with patch("store.projection.apply_to_redis", side_effect=apply):
            worker = self.background(process_one)
            try:
                self.assertTrue(entered.wait(5), "Worker did not enter its transaction")
                with self.assertRaises(ProjectionBusy):
                    restore_redis_from_db(client=untouched)
                untouched.assert_not_called()
                self.assertEqual(untouched.mock_calls, [])
                with self.assertRaisesMessage(CommandError, "다른 장바구니"):
                    call_command("run_cart_worker", "--restore", "--once", stdout=StringIO())
            finally:
                release.set()
                worker[0].join(5)
            self.assertTrue(self.completed(worker))
        self.action.refresh_from_db()
        self.assertEqual(self.action.delivery_status, "applied")

    def test_restore_excludes_workers_and_another_restore_then_releases(self):
        entered, release = Event(), Event()
        restoring = MagicMock()

        def scan(**kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Restore test was not released")
            return []

        restoring.scan_iter.side_effect = scan
        restore = self.background(lambda: restore_redis_from_db(client=restoring))
        untouched = MagicMock()
        try:
            self.assertTrue(entered.wait(5), "Restore did not enter its transaction")
            with patch("store.projection.apply_to_redis") as apply:
                self.assertFalse(process_one())
                apply.assert_not_called()
            with self.assertRaises(ProjectionBusy):
                restore_redis_from_db(client=untouched)
            self.assertEqual(untouched.mock_calls, [])
            self.action.refresh_from_db()
            self.assertEqual(self.action.delivery_status, "pending")
        finally:
            release.set()
            restore[0].join(5)
        self.assertEqual(self.completed(restore), 0)
        with patch("store.projection.apply_to_redis", return_value=timezone.now()):
            self.assertTrue(process_one())
        self.action.refresh_from_db()
        self.assertEqual(self.action.delivery_status, "applied")

    def test_failed_restore_releases_its_lock_for_another_connection(self):
        broken = MagicMock()
        broken.scan_iter.side_effect = RedisError("Controlled restore failure")
        with self.assertRaises(RedisError):
            restore_redis_from_db(client=broken)
        with patch("store.projection.apply_to_redis", return_value=timezone.now()):
            self.assertTrue(self.completed(self.background(process_one)))
        self.action.refresh_from_db()
        self.assertEqual(self.action.delivery_status, "applied")

    def test_failed_worker_rolls_back_and_releases_its_lock_for_restore(self):
        with patch("store.projection.apply_to_redis", side_effect=RedisError("Controlled worker failure")):
            with self.assertRaises(RedisError):
                self.completed(self.background(process_one))
        self.action.refresh_from_db()
        self.assertEqual(self.action.delivery_status, "pending")
        empty = MagicMock()
        empty.scan_iter.return_value = []
        self.assertEqual(restore_redis_from_db(client=empty), 0)
        empty.scan_iter.assert_called_once_with(match="rec:cart:*")

    def test_two_workers_keep_parallel_processing_on_different_carts(self):
        other = self.pending_action()
        simultaneous = Barrier(3)
        release = Event()

        def apply(action):
            simultaneous.wait(5)
            if not release.wait(5):
                raise TimeoutError("Parallel workers were not released")
            return timezone.now()

        with patch("store.projection.apply_to_redis", side_effect=apply):
            first = self.background(process_one)
            second = self.background(process_one)
            try:
                simultaneous.wait(5)
                with self.assertRaises(ProjectionBusy):
                    restore_redis_from_db(client=MagicMock())
            finally:
                release.set()
                first[0].join(5)
                second[0].join(5)
            self.assertTrue(self.completed(first))
            self.assertTrue(self.completed(second))
        self.assertEqual(
            CartAction.objects.filter(pk__in=[self.action.pk, other.pk], delivery_status="applied").count(),
            2,
        )


@skipUnless(os.environ.get("CART_RESTORE_TEST_REDIS_URL"), "Requires a dedicated disposable Redis database")
class RestoreAtomicRedisTests(TransactionTestCase):
    """Run only with the explicit isolated Redis URL; restoration owns rec:cart:*."""
    databases = {"default"}

    def setUp(self):
        self.store = Redis.from_url(os.environ["CART_RESTORE_TEST_REDIS_URL"], decode_responses=True)
        self.addCleanup(self.store.close)
        self.cart = Cart.objects.create()
        CartLine.objects.create(cart=self.cart, product_id=1004856, quantity=2)
        now = timezone.now()
        self.applied = CartAction.objects.create(
            cart=self.cart, event_id=uuid4(), action_type="add", product_id=1004856,
            quantity_delta=1, delivery_status="applied", applied_at=now, confirmed_at=now,
        )
        self.pending = CartAction.objects.create(
            cart=self.cart, event_id=uuid4(), action_type="add", product_id=1004856, quantity_delta=1,
        )
        self.seen_key, self.counts_key = redis_keys(self.cart.pk)
        self.version_key = version_key_for(self.cart.pk)
        self.store.hset(self.counts_key, "1004856", 99)
        self.store.set(self.version_key, "0004")
        self.enterContext(patch("store.projection.redis_client", return_value=self.store))

    def tearDown(self):
        self.store.delete(self.seen_key, self.counts_key, self.version_key)
        Cart.objects.filter(pk=self.cart.pk).delete()
        super().tearDown()

    def assert_restored(self):
        self.assertEqual(self.store.hgetall(self.counts_key), {"1004856": "1"})
        self.assertEqual(self.store.get(self.version_key), "0004")
        self.assertTrue(self.store.hexists(self.seen_key, str(self.applied.event_id)))
        self.assertFalse(self.store.hexists(self.seen_key, str(self.pending.event_id)))

    def test_restore_then_pending_worker_applies_each_action_only_once(self):
        self.assertEqual(restore_redis_from_db(client=self.store), 1)
        self.assert_restored()
        self.assertTrue(process_one())
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.delivery_status, "applied")
        self.assertEqual(self.store.hgetall(self.counts_key), {"1004856": "2"})
        self.assertFalse(process_one())
        apply_to_redis(self.pending, client=self.store)
        self.assertEqual(self.store.hgetall(self.counts_key), {"1004856": "2"})

    def test_failure_before_exec_preserves_the_previous_redis_state(self):
        pipeline = self.store.pipeline(transaction=True)
        with patch.object(self.store, "pipeline", return_value=pipeline), \
             patch.object(pipeline, "execute", side_effect=RedisConnectionError("Before EXEC")):
            with self.assertRaises(RedisConnectionError):
                restore_redis_from_db(client=self.store)
        self.assertEqual(self.store.hgetall(self.counts_key), {"1004856": "99"})
        self.assertFalse(self.store.exists(self.seen_key))
        self.assertEqual(restore_redis_from_db(client=self.store), 1)
        self.assert_restored()

    def test_lost_exec_reply_leaves_complete_state_and_retry_is_idempotent(self):
        pipeline = self.store.pipeline(transaction=True)
        execute = pipeline.execute

        def lost_reply(*args, **kwargs):
            execute(*args, **kwargs)
            raise RedisConnectionError("Lost EXEC reply")

        with patch.object(self.store, "pipeline", return_value=pipeline), \
             patch.object(pipeline, "execute", side_effect=lost_reply):
            with self.assertRaises(RedisConnectionError):
                restore_redis_from_db(client=self.store)
        self.assert_restored()
        self.assertEqual(restore_redis_from_db(client=self.store), 1)
        self.assert_restored()
        self.assertTrue(process_one())
        self.assertEqual(self.store.hgetall(self.counts_key), {"1004856": "2"})
