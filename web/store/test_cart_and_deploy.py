from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.conf import settings
from django.core.management import call_command
from django.db import OperationalError
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse

from .catalog_history import PUBLIC_SAMPLE_META, sample_card
from .models import Cart, CartAction, CartLine
from .projection import APPLY_EVENT, process_one, redis_keys, restore_redis_from_db, version_key_for
from .screen_events import SESSION_COOKIE, behavior_message, valid_view
from .storefront import safe_json_ld


class _FakeCartRedis:
    """In-memory Redis double implementing APPLY_EVENT and rec:cart:* key scan/delete."""

    def __init__(self):
        self.hashes = {}
        self.kv = {}
        self.tick = 0

    def set(self, key, value):
        self.kv[key] = str(value)

    def scan_iter(self, match="rec:cart:*"):
        prefix = match[:-1] if match.endswith("*") else match
        keys = set(self.hashes) | set(self.kv)
        return [key for key in keys if key.startswith(prefix)]

    def delete(self, *keys):
        for key in keys:
            self.hashes.pop(key, None)
            self.kv.pop(key, None)

    def eval(self, script, numkeys, events_key, counts_key, version_key, event_id, action_type, product_key, delta):
        assert script == APPLY_EVENT and numkeys == 3
        if self.kv.get(version_key) != "0004":
            return None
        seen_hash = self.hashes.setdefault(events_key, {})
        if event_id in seen_hash:
            return seen_hash[event_id]
        self.tick += 1
        stamp = f"1700000000.{self.tick:06d}"
        if action_type == "clear":
            self.hashes.pop(counts_key, None)
        else:
            delta_int = int(delta)
            if delta_int != 0:
                counts_hash = self.hashes.setdefault(counts_key, {})
                next_val = counts_hash.get(product_key, 0) + delta_int
                if next_val == 0:
                    counts_hash.pop(product_key, None)
                else:
                    counts_hash[product_key] = next_val
        seen_hash[event_id] = stamp
        return stamp


class CartAndDeployTests(SimpleTestCase):
    def test_restore_redis_from_db_plus_pending_worker_adds_only_once(self):
        cart_id = uuid4()
        applied_action = SimpleNamespace(
            pk=1,
            cart_id=cart_id,
            event_id=uuid4(),
            action_type="add",
            product_id=1005160,
            quantity_delta=1,
            delivery_status="applied",
            applied_at=None,
            confirmed_at=None,
            save=MagicMock(),
        )
        pending_action = SimpleNamespace(
            pk=2,
            cart_id=cart_id,
            event_id=uuid4(),
            action_type="add",
            product_id=1005160,
            quantity_delta=1,
            delivery_status="pending",
            applied_at=None,
            confirmed_at=None,
            save=MagicMock(),
        )
        fake_redis = _FakeCartRedis()
        events_key, counts_key = redis_keys(cart_id)
        version_key = version_key_for(cart_id)
        # Stale Redis data before restore must be discarded.
        fake_redis.hashes[counts_key] = {"1005160": 99}

        pending_qs = MagicMock()
        pending_qs.filter.return_value = pending_qs
        pending_qs.order_by.return_value = pending_qs
        pending_qs.first.side_effect = [pending_action, None]

        applied_qs = MagicMock()
        applied_qs.order_by.return_value = [applied_action]

        with patch("django.db.transaction.Atomic.__enter__", return_value=None), \
             patch("django.db.transaction.Atomic.__exit__", return_value=False), \
             patch("store.projection.redis_client", return_value=fake_redis), \
             patch("store.projection.CartAction.objects") as mock_objects:
            mock_objects.filter.return_value = applied_qs
            replayed = restore_redis_from_db()
            self.assertEqual(replayed, 1)
            self.assertEqual(fake_redis.kv[version_key], "0004")
            self.assertEqual(fake_redis.hashes[counts_key]["1005160"], 1)
            self.assertIn(str(applied_action.event_id), fake_redis.hashes[events_key])
            self.assertNotIn(str(pending_action.event_id), fake_redis.hashes[events_key])

            mock_objects.select_for_update.return_value = pending_qs
            self.assertTrue(process_one())
            self.assertEqual(fake_redis.hashes[counts_key]["1005160"], 2)
            self.assertEqual(pending_action.delivery_status, "applied")
            # Re-applying the already seen pending action is idempotent.
            fake_redis.eval(
                APPLY_EVENT, 3, events_key, counts_key, version_key,
                str(pending_action.event_id), "add", "1005160", "1",
            )
            self.assertEqual(fake_redis.hashes[counts_key]["1005160"], 2)

    def test_quantity_cap_99_enforced_on_add_and_update(self):
        client = Client(enforce_csrf_checks=True)
        csrf_req = RequestFactory().get("/")
        token = get_token(csrf_req)
        client.cookies[settings.CSRF_COOKIE_NAME] = csrf_req.META["CSRF_COOKIE"]

        # cart_update > 99
        with patch("store.views.guest_id", return_value=uuid4()), \
             patch("store.views.transaction.atomic", side_effect=AssertionError("should reject before db")):
            res = client.post(
                reverse("cart-update"),
                data={"event_id": str(uuid4()), "product_id": "1005160", "quantity": 100},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(res.status_code, 400)

        # cart_add when existing line already has quantity 99
        cart = SimpleNamespace(pk=uuid4(), revision=1, save=MagicMock())
        line = SimpleNamespace(quantity=99, save=MagicMock())
        line_qs = MagicMock()
        line_qs.first.return_value = line
        action_qs = MagicMock()
        action_qs.first.return_value = None

        with patch("store.views.guest_id", return_value=cart.pk), \
             patch("store.views.transaction.atomic", return_value=nullcontext()), \
             patch("store.views.transaction.set_rollback") as set_rollback, \
             patch("store.views.Cart.objects.select_for_update") as sel_cart, \
             patch("store.views.CartAction.objects.filter", return_value=action_qs), \
             patch("store.views.CartLine.objects.filter", return_value=line_qs), \
             patch("store.views.catalog_time", return_value=datetime(2019, 11, 2, tzinfo=timezone.utc)), \
             patch("store.views.cards_for_product_ids", return_value={"1005160": {"historical": True}}), \
             patch("store.views.CartAction.objects.create") as create_action:
            sel_cart.return_value.get_or_create.return_value = (cart, False)
            res_add = client.post(
                reverse("cart-add"),
                data={"event_id": str(uuid4()), "product_id": "1005160"},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(res_add.status_code, 400)
            set_rollback.assert_called_once_with(True)
            create_action.assert_not_called()

    def test_web_session_cookie_attributes_and_db_outage_and_script_escape(self):
        client = Client()
        with patch("store.storefront.catalog_time", side_effect=OperationalError("db down")), \
             patch("store.storefront.establish_guest", return_value=uuid4()):
            res = client.get(reverse("store-home"))
        self.assertEqual(res.status_code, 200)
        self.assertIn("잠시 후 다시 시도", res.content.decode("utf-8"))
        cookie = res.cookies[SESSION_COOKIE]
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(cookie["samesite"], "Lax")

        escaped = safe_json_ld({"name": "</script><script>alert(1)</script>"})
        self.assertNotIn("</script>", escaped)
        self.assertIn("\\u003c", escaped)

    def test_cart_model_tables_and_compose_healthcheck_host_header(self):
        self.assertEqual(Cart._meta.db_table, '"web"."cart"')
        self.assertEqual(CartLine._meta.db_table, '"web"."cart_line"')
        self.assertEqual(CartAction._meta.db_table, '"web"."cart_action"')
        events_key, counts_key = redis_keys("00000000-0000-4000-8000-000000000001")
        self.assertEqual(events_key, "rec:cart:{00000000-0000-4000-8000-000000000001}:events")
        self.assertEqual(counts_key, "rec:cart:{00000000-0000-4000-8000-000000000001}:counts")

        compose_text = Path(settings.BASE_DIR, "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("DJANGO_ALLOWED_HOSTS", compose_text)
        self.assertIn("headers={'Host': host}", compose_text)
        with patch.dict(os.environ, {"DJANGO_ALLOWED_HOSTS": "192.168.0.232"}, clear=False):
            hosts = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost").split(",") if h.strip()]
            raw = hosts[0] if hosts else "localhost"
            host = "localhost" if raw == "*" else ("check" + raw if raw.startswith(".") else raw)
            self.assertEqual(host, "192.168.0.232")

    def test_two_tab_expected_revision_conflict_returns_409_and_matching_revision_succeeds(self):
        client = Client(enforce_csrf_checks=True)
        csrf_req = RequestFactory().get("/")
        token = get_token(csrf_req)
        client.cookies[settings.CSRF_COOKIE_NAME] = csrf_req.META["CSRF_COOKIE"]

        cart = SimpleNamespace(pk=uuid4(), revision=4, save=MagicMock())
        line = SimpleNamespace(quantity=3, save=MagicMock())
        line_qs = MagicMock()
        line_qs.first.return_value = line
        action_qs = MagicMock()
        action_qs.first.return_value = None
        snapshot = {"revision": 4, "quantity": 3, "total": 300, "items": [{"product_id": "1005160", "quantity": 3}]}

        with patch("store.views.guest_id", return_value=cart.pk), \
             patch("store.views.transaction.atomic", return_value=nullcontext()), \
             patch("store.views.Cart.objects.select_for_update") as sel_cart, \
             patch("store.views.CartAction.objects.filter", return_value=action_qs), \
             patch("store.views.CartLine.objects.filter", return_value=line_qs), \
             patch("store.views.catalog_time", return_value=datetime(2019, 11, 2, tzinfo=timezone.utc)), \
             patch("store.views.cards_for_product_ids", return_value={"1005160": {"historical": True}}), \
             patch("store.views.CartAction.objects.create") as create_action, \
             patch("store.views.cart_snapshot", return_value=snapshot):
            sel_cart.return_value.get_or_create.return_value = (cart, False)

            stale = client.post(
                reverse("cart-update"),
                data={"event_id": str(uuid4()), "product_id": "1005160", "quantity": 5, "expected_revision": 3},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(stale.json()["cart"], snapshot)
            create_action.assert_not_called()
            line.save.assert_not_called()

            matched = client.post(
                reverse("cart-update"),
                data={"event_id": str(uuid4()), "product_id": "1005160", "quantity": 5, "expected_revision": 4},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(matched.status_code, 200)
            self.assertEqual(line.quantity, 5)
            create_action.assert_called_once()

    def test_run_cart_worker_restore_flag_calls_restore_before_process_one(self):
        order = []
        with patch("store.management.commands.run_cart_worker.restore_redis_from_db",
                   side_effect=lambda: (order.append("restore"), 2)[1]) as restore_mock, \
             patch("store.management.commands.run_cart_worker.process_one",
                   side_effect=lambda: (order.append("process"), False)[1]) as process_mock:
            call_command("run_cart_worker", "--restore", "--once")
        restore_mock.assert_called_once_with()
        process_mock.assert_called_once_with()
        self.assertEqual(order, ["restore", "process"])

    def test_rewind_allows_quantity_decrease_without_catalog_history_but_blocks_increase(self):
        client = Client(enforce_csrf_checks=True)
        csrf_req = RequestFactory().get("/")
        token = get_token(csrf_req)
        client.cookies[settings.CSRF_COOKIE_NAME] = csrf_req.META["CSRF_COOKIE"]

        cart = SimpleNamespace(pk=uuid4(), revision=2, save=MagicMock())
        line = SimpleNamespace(quantity=5, save=MagicMock())
        line_qs = MagicMock()
        line_qs.first.return_value = line
        action_qs = MagicMock()
        action_qs.first.return_value = None

        with patch("store.views.guest_id", return_value=cart.pk), \
             patch("store.views.transaction.atomic", return_value=nullcontext()), \
             patch("store.views.transaction.set_rollback") as set_rollback, \
             patch("store.views.Cart.objects.select_for_update") as sel_cart, \
             patch("store.views.CartAction.objects.filter", return_value=action_qs), \
             patch("store.views.CartLine.objects.filter", return_value=line_qs), \
             patch("store.views.Product.objects.filter") as prod_filter, \
             patch("store.views.catalog_time", return_value=datetime(2019, 10, 1, tzinfo=timezone.utc)), \
             patch("store.views.cards_for_product_ids", return_value={}), \
             patch("store.views.CartAction.objects.create") as create_action, \
             patch("store.views.cart_snapshot", return_value={"revision": 3, "quantity": 2, "total": 0, "items": []}):
            sel_cart.return_value.get_or_create.return_value = (cart, False)
            prod_filter.return_value.exists.return_value = False

            dec_res = client.post(
                reverse("cart-update"),
                data={"event_id": str(uuid4()), "product_id": "1005160", "quantity": 2},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(dec_res.status_code, 200)
            self.assertEqual(line.quantity, 2)
            create_action.assert_called_once()

            inc_res = client.post(
                reverse("cart-update"),
                data={"event_id": str(uuid4()), "product_id": "1005160", "quantity": 6},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(inc_res.status_code, 404)
            set_rollback.assert_called_once_with(True)

    def test_public_sample_products_have_positive_ids_and_valid_behavior_payload(self):
        clock = SimpleNamespace(at=datetime(2019, 11, 2, tzinfo=timezone.utc), run_id="run-public-sample")
        self.assertEqual(len(PUBLIC_SAMPLE_META), 4)
        for pid, (category_id, category_code, _brand, source_price) in PUBLIC_SAMPLE_META.items():
            self.assertGreater(int(pid), 0)
            card = sample_card(SimpleNamespace(pk=pid, category=category_code, price=int(round(source_price))))
            self.assertTrue(card["historical"])
            self.assertEqual(card["category_id"], category_id)
            self.assertIsNotNone(card["source_price"])
            payload = {
                "event_id": f"web:{uuid4()}",
                "sequence": 1,
                "product_id": pid,
                "raw_session_id": f"web-{uuid4()}",
            }
            self.assertTrue(valid_view(payload))
            msg = behavior_message(None, payload, clock, card, "cart")
            self.assertGreater(int(msg["product_id"]), 0)
            self.assertEqual(msg["category_id"], category_id)
            self.assertEqual(msg["event_type"], "cart")
