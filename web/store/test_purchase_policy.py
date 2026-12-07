"""Purchase progress, idempotent retries and the browser's confirmed scope."""
import json
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from time import monotonic
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from django.db import OperationalError
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from kafka.errors import KafkaTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError

from . import purchase, screen_events, storefront
from .catalog_history import CatalogClockUnavailable, catalog_time
from .replay_clock import CURRENT_CLOCK_KEY, READ_CLOCK, ReplayClock, ReplayClockUnavailable, read_clock


def response_body(response):
    return json.loads(response.content)


class PurchasePolicyTests(SimpleTestCase):
    def setUp(self):
        self.guest = uuid4()
        self.clock = ReplayClock("replaying", "purchase-policy-run",
                                 datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc))
        self.payload = {
            "checkout_id": str(uuid4()), "raw_session_id": f"web-{uuid4()}",
            "mode": "cart", "cart_revision": 7,
            "items": [{"product_id": str(1005160 + index), "event_id": f"web:{uuid4()}",
                       "sequence": index + 1, "quantity": index + 1} for index in range(3)],
        }
        self.bundle = {"cursor": 9, "items": []}
        for item in self.payload["items"]:
            card = {
                "id": item["product_id"], "historical": True,
                "category_id": "2053013555631882655", "category_code": "electronics.smartphone",
                "brand": "sample", "brand_display": "sample", "price": 10.0,
                "source_price": 10.0, "price_unit": "",
            }
            wire = json.dumps(screen_events.behavior_message(
                None, purchase.screen_event(item, self.payload["raw_session_id"]),
                self.clock, card, "purchase",
            ))
            self.bundle["items"].append({
                "card": card, "line_id": item["sequence"], "start_quantity": item["quantity"],
                "quantity": item["quantity"], "wire": wire,
            })
        self.item_acks = {}
        self.event_wires = {}
        self.event_acks = {}
        self.completed = None
        self.reservation_result = None
        self.delivery_errors = {}
        self.saved_ack_error = None
        self.finish_error = None
        self.messages = []
        # The Redis and Kafka boundaries retain their observable values across
        # calls; reserve, publish_one and publish_purchase run production code.
        # Lua atomicity and actual broker outages belong to integration tests.
        self.store = MagicMock()
        self.store.hmget.side_effect = self.redis_hmget
        self.store.eval.side_effect = self.redis_eval
        self.producer = self.enterContext(patch("store.screen_events.behavior_producer")).return_value
        self.producer.send.side_effect = self.broker_send
        self.apply = self.enterContext(patch("store.purchase.apply_purchase"))
        self.prepare = self.enterContext(patch("store.purchase.prepare"))

    def redis_hmget(self, key, *fields):
        if len(fields) == 1 and isinstance(fields[0], list):
            return [self.item_acks.get(field) for field in fields[0]]
        self.assertEqual(fields, ("wire", "ack"))
        return self.event_wires.get(key), self.event_acks.get(key)

    def redis_eval(self, script, count, *args):
        if script == purchase.RESERVE:
            if self.reservation_result is not None:
                return self.reservation_result
            return ["done", self.completed] if self.completed else ["pending", "token", json.dumps(self.bundle)]
        if script == screen_events.PIN_MESSAGE:
            key, wire, _owner = args
            self.event_wires.setdefault(key, wire)
            return self.event_wires[key], self.event_acks.get(key)
        if script == screen_events.SAVE_ACK:
            key, _owner, receipt = args
            self.event_acks.setdefault(key, receipt)
            return self.event_acks[key]
        if script == purchase.SAVE_ITEM_ACK:
            _group, _token, field, receipt = args
            if self.saved_ack_error is not None and field == "ack:1":
                raise self.saved_ack_error
            self.item_acks.setdefault(field, receipt)
            return self.item_acks[field]
        if script == purchase.FINISH:
            if self.finish_error is not None:
                raise self.finish_error
            self.completed = args[4]
            return self.completed
        self.fail("Unexpected Redis operation")

    def broker_send(self, topic, *, key, value):
        message = json.loads(value)
        self.messages.append(message)
        self.assertEqual(topic, "rec_behavior")
        self.assertEqual(key.decode(), self.payload["raw_session_id"])
        delivery = Mock()
        error = self.delivery_errors.get(message["sequence"])
        if error is not None:
            delivery.get.side_effect = error
        else:
            delivery.get.return_value = SimpleNamespace(topic=topic, partition=2, offset=40 + len(self.messages))
        return delivery

    def publish(self):
        return purchase.publish_purchase(self.payload, None, self.guest, self.clock,
                                         "rec_behavior", self.store, monotonic() + 30)

    def assert_progress(self, response, code, acknowledged):
        self.assertEqual(response.status_code, 503)
        body = response_body(response)
        self.assertEqual(body["code"], code)
        self.assertEqual(body["checkout_id"], self.payload["checkout_id"])
        self.assertEqual(body["acknowledged"], acknowledged)
        self.assertEqual(body["total"], 3)
        self.assertEqual(response["Retry-After"], "1")
        self.assertNotIn("complete_url", body)

    def test_partial_kafka_ack_failure_does_not_apply_the_database_purchase(self):
        self.delivery_errors[3] = KafkaTimeoutError()
        self.assert_progress(self.publish(), "purchase_partial", 2)
        self.assertEqual(len(self.item_acks), 2)
        self.apply.assert_not_called()
        self.assertIsNone(self.completed)

    def test_partial_redis_failure_reports_broker_acks_even_if_the_group_ack_write_failed(self):
        self.saved_ack_error = RedisConnectionError()
        self.assert_progress(self.publish(), "purchase_partial", 2)
        self.assertEqual(len(self.item_acks), 1)
        self.assertEqual(len(self.event_acks), 2)
        self.apply.assert_not_called()

    def test_deadline_after_partial_acks_retains_partial_metadata(self):
        with patch("store.purchase.remaining_seconds", side_effect=[5, 5, 5, screen_events.ScreenUnavailable()]):
            response = self.publish()
        self.assert_progress(response, "purchase_partial", 2)
        self.assertEqual(len(self.messages), 2)
        self.apply.assert_not_called()

    def test_non_success_upstream_response_retains_partial_metadata(self):
        real_publish = purchase.publish_one

        def interrupted(payload, *args, **kwargs):
            if payload["sequence"] == 3:
                return JsonResponse({"error": "broker unavailable"}, status=503)
            return real_publish(payload, *args, **kwargs)

        with patch("store.purchase.publish_one", side_effect=interrupted):
            response = self.publish()
        self.assert_progress(response, "purchase_partial", 2)
        self.apply.assert_not_called()

    def test_retry_of_same_checkout_skips_saved_items_and_completes_with_original_ids(self):
        self.delivery_errors[3] = KafkaTimeoutError()
        self.assert_progress(self.publish(), "purchase_partial", 2)
        self.delivery_errors.clear()

        response = self.publish()

        self.assertEqual(response.status_code, 200)
        body = response_body(response)
        self.assertEqual(body["checkout_id"], self.payload["checkout_id"])
        self.assertEqual(body["complete_url"], f"/store/complete/{self.payload['checkout_id']}/")
        self.assertEqual([ack["event_id"] for ack in body["receipts"]],
                         [item["event_id"] for item in self.payload["items"]])
        self.assertEqual([message["sequence"] for message in self.messages], [1, 2, 3, 3])
        self.assertEqual(self.messages[2], self.messages[3])
        self.apply.assert_called_once()
        self.assertEqual(self.apply.call_args.args[1], self.payload["items"])
        self.prepare.assert_not_called()

    def test_completed_checkout_returns_saved_receipt_without_republishing_or_applying(self):
        first = self.publish()
        self.assertEqual(first.status_code, 200)
        self.producer.reset_mock()
        self.apply.reset_mock()
        self.store.hmget.reset_mock()

        repeated = self.publish()

        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(response_body(repeated), response_body(first))
        self.producer.send.assert_not_called()
        self.apply.assert_not_called()
        self.store.hmget.assert_not_called()

    def test_retry_after_group_ack_write_failure_reuses_the_saved_event_receipt(self):
        self.saved_ack_error = RedisConnectionError()
        self.assert_progress(self.publish(), "purchase_partial", 2)
        self.saved_ack_error = None

        response = self.publish()

        self.assertEqual(response.status_code, 200)
        self.assertEqual([message["sequence"] for message in self.messages], [1, 2, 3])
        self.assertEqual(len(response_body(response)["receipts"]), 3)
        self.apply.assert_called_once()

    def test_failure_after_all_acks_reports_unknown_for_database_or_receipt_finalization(self):
        for stage in ("database", "receipt"):
            with self.subTest(stage=stage):
                if stage == "database":
                    self.apply.side_effect = OperationalError("database unavailable")
                else:
                    self.apply.side_effect = None
                    self.finish_error = RedisConnectionError()
                response = self.publish()
                self.assert_progress(response, "purchase_unknown", 3)
                self.assertEqual(len(self.item_acks), 3)
                self.assertIsNone(self.completed)
        self.assertEqual(len(self.messages), 3, "the second attempt reuses all saved broker ACKs")

    def test_failure_before_any_ack_reports_unknown_with_zero_confirmed_items(self):
        self.delivery_errors[1] = KafkaTimeoutError()
        self.assert_progress(self.publish(), "purchase_unknown", 0)
        self.apply.assert_not_called()

    def test_failure_before_loading_saved_progress_reports_an_unknown_ack_count(self):
        for stage in ("reservation", "saved_acks"):
            if stage == "reservation":
                boundary = patch("store.purchase.reserve", side_effect=RedisConnectionError())
            else:
                boundary = patch.object(self.store, "hmget", side_effect=RedisConnectionError())
            with self.subTest(stage=stage), boundary:
                self.assert_progress(self.publish(), "purchase_unknown", None)
        self.producer.send.assert_not_called()
        self.apply.assert_not_called()

    def test_validation_and_conflict_errors_keep_their_original_4xx_response(self):
        self.reservation_result = ["changed"]
        conflict = self.publish()
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(set(response_body(conflict)), {"error"})
        self.reservation_result = ["missing"]
        for status in (404, 422):
            with self.subTest(status=status):
                self.prepare.side_effect = purchase.PurchaseError("상품 검증 실패", status)
                response = self.publish()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response_body(response), {"error": "상품 검증 실패"})
        self.producer.send.assert_not_called()
        self.apply.assert_not_called()

    def test_admission_failure_cannot_claim_the_background_jobs_ack_count(self):
        request = RequestFactory().post("/api/behavior/purchase/", self.payload, content_type="application/json")
        request.COOKIES[screen_events.SESSION_COOKIE] = self.payload["raw_session_id"][4:]
        request.session = {"guest_id": str(self.guest)}
        for error in (screen_events.ScreenUnavailable(), ReplayClockUnavailable(),
                      screen_events.FutureTimeout(), RedisConnectionError(), KafkaTimeoutError(),
                      OperationalError("database unavailable")):
            with self.subTest(error=type(error).__name__), \
                    patch("store.screen_events.admit_behavior", side_effect=error):
                response = screen_events.record_behavior(request, kind="purchase")
                self.assert_progress(response, "purchase_unknown", None)

    def test_invalid_purchase_request_is_400_before_admission(self):
        invalid = {**self.payload, "items": [{**self.payload["items"][0], "quantity": 0}]}
        request = RequestFactory().post("/api/behavior/purchase/", invalid, content_type="application/json")
        with patch("store.screen_events.admit_behavior") as admit:
            response = screen_events.record_behavior(request, kind="purchase")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response_body(response)), {"error"})
        admit.assert_not_called()


class _BodyAttributes(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.attributes = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.attributes = dict(attrs)


class StoreScopeContextTests(SimpleTestCase):
    def setUp(self):
        self.observed_at = datetime(2026, 12, 7, 9, 0, 0, 123456, tzinfo=timezone.utc)

    def clock_snapshot(self, fields):
        return [[str(int(self.observed_at.timestamp())), str(self.observed_at.microsecond)],
                [value for pair in fields.items() for value in pair]]

    def request(self, authenticated=False):
        request = RequestFactory().get("/store/cart/")
        request.session = {}
        request.web_session_id = str(uuid4())
        request.user = SimpleNamespace(is_authenticated=authenticated, pk=42)
        return request

    def render_body(self, request):
        context = storefront.base_context(request, "cart")
        html = render_to_string("store_base.html", context, request=request)
        return context, _BodyAttributes(html).attributes

    def test_confirmed_replay_scope_and_auth_are_reused_without_another_redis_read(self):
        for status in ("replaying", "operator_paused", "waiting_daily_batch"):
            with self.subTest(status=status):
                request = self.request(authenticated=True)
                store = Mock()
                store.eval.return_value = self.clock_snapshot({
                    "status": status, "replay_run_id": "confirmed-run",
                    "replay_time_utc": "2019-11-03T12:00:00Z",
                })
                with patch("store.replay_clock.redis_client", return_value=store):
                    at = catalog_time(request)
                    context, attributes = self.render_body(request)
                self.assertEqual(at, datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc))
                self.assertEqual(context["replay_status"], status)
                self.assertEqual(attributes["data-replay-status"], status)
                self.assertEqual(attributes["data-replay-run-id"], "confirmed-run")
                self.assertEqual(context["scope_observed_at"], "2026-12-07T09:00:00.123456Z")
                self.assertEqual(attributes["data-scope-observed-at"], "2026-12-07T09:00:00.123456Z")
                self.assertNotEqual(context["scope_observed_at"], at.isoformat())
                self.assertEqual(attributes["data-auth-state"], "auth")
                self.assertNotIn("data-user-id", attributes)
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)
                store.hgetall.assert_not_called()
                store.time.assert_not_called()

    def test_no_replay_has_an_empty_run_id_and_anonymous_auth_state(self):
        request = self.request()
        store = Mock()
        store.eval.return_value = self.clock_snapshot({"status": "no_replay", "replay_run_id": "stale-run"})
        with patch("store.replay_clock.redis_client", return_value=store):
            catalog_time(request)
            context, attributes = self.render_body(request)
        self.assertEqual(context["replay_status"], "no_replay")
        self.assertIsNone(context["replay_run_id"])
        self.assertEqual(attributes["data-replay-run-id"], "")
        self.assertEqual(attributes["data-scope-observed-at"], "2026-12-07T09:00:00.123456Z")
        self.assertEqual(attributes["data-auth-state"], "anon")
        store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    def test_cached_clock_failure_stays_unavailable_without_another_redis_read(self):
        request = self.request()
        store = Mock()
        store.eval.side_effect = RedisConnectionError()
        with patch("store.replay_clock.redis_client", return_value=store):
            with self.assertRaises(CatalogClockUnavailable):
                catalog_time(request)
            context, attributes = self.render_body(request)
            with self.assertRaises(ReplayClockUnavailable):
                read_clock(request)
        self.assertEqual(context["replay_status"], "clock_unavailable")
        self.assertEqual(attributes["data-replay-status"], "clock_unavailable")
        self.assertEqual(attributes["data-replay-run-id"], "")
        self.assertIsNone(context["scope_observed_at"])
        self.assertEqual(attributes["data-scope-observed-at"], "")
        store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    def test_page_without_a_catalog_clock_does_not_invent_no_replay_or_read_redis(self):
        request = self.request()
        del request.user
        with patch("store.replay_clock.redis_client") as client:
            context, attributes = self.render_body(request)
        self.assertEqual(context["replay_status"], "clock_unavailable")
        self.assertEqual(attributes["data-replay-run-id"], "")
        self.assertEqual(attributes["data-scope-observed-at"], "")
        self.assertEqual(attributes["data-auth-state"], "anon")
        client.assert_not_called()

    def test_observation_time_is_utc_with_six_fractional_digits(self):
        for micros, expected in ((0, "2026-12-07T09:00:00.000000Z"), (7, "2026-12-07T09:00:00.000007Z")):
            with self.subTest(micros=micros):
                request = self.request()
                request._store_replay_clock = ReplayClock(
                    "replaying", "confirmed-run", datetime(2019, 11, 3, tzinfo=timezone.utc),
                    datetime(2026, 12, 7, 18, 0, 0, micros, tzinfo=timezone(timedelta(hours=9))),
                )
                with patch("store.replay_clock.redis_client") as client:
                    context, attributes = self.render_body(request)
                self.assertEqual(context["scope_observed_at"], expected)
                self.assertEqual(attributes["data-scope-observed-at"], expected)
                client.assert_not_called()

    @override_settings(PURCHASE_TIMEOUT_MS=18_000)
    def test_purchase_wait_limit_is_supplied_from_settings_to_the_body(self):
        context, attributes = self.render_body(self.request())
        self.assertEqual(context["purchase_timeout_ms"], 18_000)
        self.assertEqual(attributes["data-purchase-timeout-ms"], "18000")
