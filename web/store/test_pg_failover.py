"""Opt-in tests against TWO disposable, migrated PostgreSQL databases.

Run with DJANGO_SETTINGS_MODULE=cartsite.settings, PG_FAILOVER_HOST_A/B and
POSTGRES_DB/USER/PASSWORD set: python -m unittest -v store.test_pg_failover.
Both servers must have the normal Django migrations. No replication is claimed.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import django
from django.apps import apps
if not apps.ready:
    django.setup()

from django.core.management import call_command
from django.db import DatabaseError, OperationalError, connection, transaction
from django.test import RequestFactory, override_settings
import psycopg
from psycopg.errors import UniqueViolation
from redis import Redis

from pg_failover_test_support import SwitchingProxy
from store import db_retry
from store.management.commands import run_cart_worker
from store.models import Cart, CartAction, CartLine, Product
from store.projection import redis_keys, version_key_for
from store.purchase import apply_purchase, prepare, reserve
from store.views import cart_add, mutate_cart


ENABLED = bool(os.getenv("PG_FAILOVER_HOST_A") and os.getenv("PG_FAILOVER_HOST_B"))


@unittest.skipUnless(ENABLED, "Requires two disposable PG_FAILOVER_HOST_A/B servers")
class DjangoPgFailoverTests(unittest.TestCase):
    def setUp(self):
        self.host_a = os.environ["PG_FAILOVER_HOST_A"]
        self.host_b = os.environ["PG_FAILOVER_HOST_B"]
        self.original_host = connection.settings_dict["HOST"]
        self.original_port = connection.settings_dict["PORT"]
        self.connect_to(self.host_a)
        self.guest = uuid4()
        self.event = uuid4()
        self.product = Product.objects.create(
            id="pg204-" + uuid4().hex[:16], catalog_id=-(uuid4().int % 10**12 + 1),
            name="failover fixture", category="test", price=100, art=30000,
            description="Synthetic integration fixture",
        )

    def tearDown(self):
        for host in (self.host_a, self.host_b):
            self.connect_to(host)
            Cart.objects.filter(pk=self.guest).delete()
            Product.objects.filter(pk=self.product.pk).delete()
        self.connect_to(self.original_host, self.original_port)

    def connect_to(self, host, port=5432):
        connection.close()
        connection.settings_dict["HOST"] = host
        connection.settings_dict["PORT"] = str(port)

    def request(self, *, event=None, **extra):
        request = RequestFactory().post("/cart/add/", {
            "event_id": str(event or self.event), "product_id": self.product.pk, **extra,
        }, content_type="application/json")
        request.session = {"guest_id": str(self.guest)}
        return request

    def admin(self):
        return psycopg.connect(host=self.host_a, dbname=os.environ["POSTGRES_DB"],
                               user=os.environ["POSTGRES_USER"], autocommit=True)

    def assert_once(self, quantity=1):
        self.assertEqual(CartLine.objects.filter(cart_id=self.guest).count(), 1)
        self.assertEqual(CartLine.objects.get(cart_id=self.guest).quantity, quantity)
        self.assertEqual(CartAction.objects.filter(cart_id=self.guest, event_id=self.event).count(), 1)

    @contextmanager
    def lost_commit_reply(self, table='"web"."cart_action"'):
        original_commit = connection.commit
        state = {"armed": False, "lost": 0}

        def watch(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if table in sql and sql.startswith(("INSERT", "UPDATE")):
                state["armed"] = True
            return result

        def commit():
            original_commit()  # The rows really are durable before the injected fault.
            if state["armed"] and not state["lost"]:
                state["lost"] += 1
                connection.connection.close()
                raise OperationalError("Injected connection loss after actual COMMIT")

        with connection.execute_wrapper(watch), patch.object(connection, "commit", side_effect=commit):
            yield state
        self.assertEqual(state["lost"], 1)

    def test_proxy_switch_reconnects_without_restarting_and_writes_on_b(self):
        with SwitchingProxy(self.host_a) as proxy:
            self.connect_to("127.0.0.1", proxy.port)
            with connection.cursor() as cursor:
                cursor.execute("SELECT inet_server_addr()::text")
                before = cursor.fetchone()[0]
            proxy.switch(self.host_b)
            request = RequestFactory().post("/cart/clear/", {"event_id": str(self.event)},
                                            content_type="application/json")
            request.session = {"guest_id": str(self.guest)}
            result = mutate_cart(request, "clear")
            self.assertEqual(result.status_code, 200)
            with connection.cursor() as cursor:
                cursor.execute("SELECT inet_server_addr()::text")
                after = cursor.fetchone()[0]
            self.assertNotEqual(before, after)
            self.assertEqual(CartAction.objects.filter(cart_id=self.guest, event_id=self.event).count(), 1)
            print(json.dumps({"case": "django_proxy_switch", "before": before, "after": after,
                              "status": result.status_code, "action_rows": 1}), flush=True)

    def test_actual_read_only_twice_then_third_attempt_commits(self):
        failures = []
        def readonly(execute, sql, params, many, context):
            if '"web"."cart"' in sql and sql.startswith("SELECT") and len(failures) < 2:
                execute("SET TRANSACTION READ ONLY", None, False, context)
                try:
                    return execute(sql, params, many, context)
                except DatabaseError as error:
                    failures.append(error.__cause__.sqlstate)
                    raise
            return execute(sql, params, many, context)
        with connection.execute_wrapper(readonly):
            response = mutate_cart(self.request(), "add")
        self.assertEqual(failures, ["25006", "25006"])
        self.assertEqual(response.status_code, 200)
        self.assert_once()
        print(json.dumps({"case": "django_read_only", "sqlstates": failures,
                          "quantity": 1, "action_rows": 1}), flush=True)

    def test_actual_backend_termination_twice_then_success(self):
        terminated = []
        def terminate(execute, sql, params, many, context):
            if '"web"."cart"' in sql and sql.startswith("SELECT") and len(terminated) < 2:
                pid = connection.connection.info.backend_pid
                with self.admin() as admin:
                    self.assertTrue(admin.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone()[0])
                terminated.append(pid)
            return execute(sql, params, many, context)
        with connection.execute_wrapper(terminate):
            response = mutate_cart(self.request(), "add")
        self.assertEqual(len(set(terminated)), 2)
        self.assertEqual(response.status_code, 200)
        self.assert_once()

    def test_cart_commit_reply_loss_and_client_retry_keep_one_quantity_and_action(self):
        with self.lost_commit_reply():
            response = mutate_cart(self.request(), "add")
        self.assertTrue(json.loads(response.content)["replayed"])
        self.assert_once()
        self.assertTrue(json.loads(mutate_cart(self.request(), "add").content)["replayed"])
        self.assert_once()
        conflict = mutate_cart(self.request(quantity=2), "update")
        self.assertEqual(conflict.status_code, 409)
        self.assert_once()
        print(json.dumps({"case": "django_committed_reply_loss", "quantity": 1,
                          "cart_line_rows": 1, "cart_action_rows": 1, "duplicates": 0}), flush=True)

    def test_purchase_commit_reply_loss_subtracts_only_once(self):
        cart = Cart.objects.create(pk=self.guest)
        line = CartLine.objects.create(cart=cart, product_id=self.product.catalog_id, quantity=3)
        items = [{"event_id": f"web:{self.event}", "product_id": str(self.product.catalog_id), "quantity": 2}]
        bundle = {"cursor": 0, "items": [{"line_id": line.pk, "start_quantity": 3}]}
        store = SimpleNamespace(hget=lambda *args: "token")
        with self.lost_commit_reply():
            apply_purchase(self.guest, items, bundle, store, "checkout", "token", monotonic() + 5)
        apply_purchase(self.guest, items, bundle, store, "checkout", "token", monotonic() + 5)
        self.assert_once(quantity=1)
        action = CartAction.objects.get(cart=cart, event_id=self.event)
        self.assertEqual(action.quantity_delta, -2)
        cart.refresh_from_db()
        self.assertEqual(cart.revision, 1)
        print(json.dumps({"case": "purchase_committed_reply_loss", "before": 3, "after": 1,
                          "purchase_actions": 1, "duplicates": 0}), flush=True)

    def test_worker_commit_reply_loss_does_not_repeat_redis_delta(self):
        mutate_cart(self.request(), "add")
        with self.lost_commit_reply():
            call_command("run_cart_worker", once=True)
        action = CartAction.objects.get(cart_id=self.guest, event_id=self.event)
        self.assertEqual(action.delivery_status, "applied")
        store = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
        events, counts = redis_keys(self.guest)
        try:
            self.assertEqual(store.hget(counts, str(self.product.catalog_id)), "1")
            self.assertEqual(store.hlen(events), 1)
            print(json.dumps({"case": "worker_committed_reply_loss", "redis_quantity": 1,
                              "redis_event_count": 1, "delivery_status": "applied"}), flush=True)
        finally:
            store.delete(events, counts, version_key_for(self.guest))
            store.close()

    def test_lock_wait_respects_short_budget_and_http_503(self):
        cart = Cart.objects.create(pk=self.guest)
        with self.admin() as admin, admin.transaction():
            admin.execute('SELECT * FROM web.cart WHERE cart_id = %s FOR UPDATE', (cart.pk,))
            start = monotonic()
            with override_settings(POSTGRES_RETRY_TIMEOUT_S=0.15):
                response = cart_add(self.request())
            elapsed = monotonic() - start
        self.assertEqual(response.status_code, 503)
        self.assertLess(elapsed, 0.5)
        self.assertEqual(CartAction.objects.filter(cart=cart).count(), 0)
        print(json.dumps({"case": "django_request_budget", "elapsed_ms": round(elapsed * 1000, 2),
                          "status": response.status_code, "action_rows": 0}), flush=True)

    def test_retry_limit_nontransient_and_expired_deadline(self):
        operation = Mock(side_effect=OperationalError("offline"))
        with patch("store.db_retry.sleep") as sleep:
            with self.assertRaises(OperationalError):
                db_retry.run_db_retry(operation)
        self.assertEqual(operation.call_count, 4)
        self.assertEqual([item.args[0] for item in sleep.call_args_list], [0.2, 0.5, 1.0])
        constraint = Mock(side_effect=UniqueViolation("do not retry constraints"))
        with self.assertRaises(UniqueViolation):
            db_retry.run_db_retry(constraint)
        self.assertEqual(constraint.call_count, 1)
        expired = Mock()
        with self.assertRaises(OperationalError):
            db_retry.run_db_retry(expired, deadline=monotonic() - 1)
        expired.assert_not_called()
        for code in ("25006", "57P01", "57P02", "57P03", "08001", "08006"):
            inner = psycopg.errors.lookup(code)("synthetic classified fault")
            outer = DatabaseError("wrapped")
            outer.__cause__ = inner
            self.assertTrue(db_retry.is_transient(outer), code)
        self.assertFalse(db_retry.is_transient(psycopg.errors.QueryCanceled("deadline")))

    def test_no_retry_inside_caller_owned_transaction(self):
        operation = Mock(side_effect=OperationalError("caller must roll back"))
        with transaction.atomic():
            with self.assertRaises(OperationalError):
                db_retry.run_db_retry(operation)
        self.assertEqual(operation.call_count, 1)

    def test_direct_checkout_resumes_after_reservation_survives_prepare_rollback(self):
        store = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
        raw = f"web-{uuid4()}"
        prefix = f"web:purchase:{{{self.guest}}}"
        keys = [f"{prefix}:test-{uuid4()}", f"{prefix}:active", f"{prefix}:event:{self.event}"]
        item = {"event_id": f"web:{self.event}", "product_id": "1004856", "quantity": 1, "sequence": 1}
        payload = {"checkout_id": str(uuid4()), "mode": "direct", "items": [item], "raw_session_id": raw, "cart_revision": None}
        card = {"id": "1004856", "historical": True, "category_id": "1", "category_code": "test",
                "brand": "test", "price": 100, "source_price": 100}
        clock = SimpleNamespace(at=datetime.now(timezone.utc), run_id=None)
        try:
            with patch("store.purchase.cards_for_product_ids", return_value={"1004856": card}), \
                    patch.object(connection, "commit", side_effect=OperationalError("lost before COMMIT")), \
                    override_settings(POSTGRES_RETRY_TIMEOUT_S=0.15):
                with self.assertRaises(OperationalError):
                    prepare(payload, self.guest, None, clock, store, keys, "signature", monotonic() + 1)
            self.assertFalse(Cart.objects.filter(pk=self.guest).exists())
            status, token, encoded = reserve(store, keys, "signature", "direct")
            self.assertEqual(status, "pending")
            bundle = json.loads(encoded)
            apply_purchase(self.guest, [item], bundle, store, keys[0], token, monotonic() + 2)
            apply_purchase(self.guest, [item], bundle, store, keys[0], token, monotonic() + 2)
            self.assertTrue(Cart.objects.filter(pk=self.guest).exists())
            self.assertEqual(CartAction.objects.filter(cart_id=self.guest, event_id=self.event).count(), 1)
            self.assertEqual(CartLine.objects.filter(cart_id=self.guest).count(), 0)
        finally:
            store.delete(*keys)
            store.close()

    def test_worker_query_timeout_waits_for_next_loop(self):
        timeout = OperationalError("statement deadline")
        timeout.__cause__ = psycopg.errors.QueryCanceled("statement deadline")
        stop = Event()
        with (
            TemporaryDirectory() as drain_dir,
            patch.object(run_cart_worker, "DRAIN_DIR", Path(drain_dir)),
            patch.object(run_cart_worker, "Event", return_value=stop),
            patch.object(stop, "wait", return_value=False) as wait,
            patch.object(run_cart_worker, "process_one", side_effect=[timeout, KeyboardInterrupt]) as process,
        ):
            with self.assertRaises(KeyboardInterrupt):
                call_command("run_cart_worker", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(process.call_count, 2)
        wait.assert_called_once_with(1)

    def test_statement_timeout_does_not_leak_to_next_request(self):
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            before = cursor.fetchone()[0]
        response = mutate_cart(self.request(), "add")
        self.assertEqual(response.status_code, 200)
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            self.assertEqual(cursor.fetchone()[0], before)

    def test_initial_read_only_connection_is_rejected_by_default_write_target(self):
        original_options = connection.settings_dict["OPTIONS"]
        self.assertEqual(original_options["target_session_attrs"], "read-write")
        connection.close()
        connection.settings_dict["OPTIONS"] = {
            **original_options, "options": "-c default_transaction_read_only=on",
        }
        original_connect = connection.get_new_connection
        try:
            with patch.object(connection, "get_new_connection", wraps=original_connect) as connect:
                response = cart_add(self.request())
            self.assertEqual(response.status_code, 503)
            self.assertEqual(connect.call_count, 4)
        finally:
            connection.close()
            connection.settings_dict["OPTIONS"] = original_options
        self.assertFalse(Cart.objects.filter(pk=self.guest).exists())
