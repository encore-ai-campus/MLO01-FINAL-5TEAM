import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.conf import settings
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse
from kafka.errors import KafkaTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError

from .replay_clock import CURRENT_CLOCK_KEY, READ_CLOCK
from .screen_events import PIN_MESSAGE, SESSION_COOKIE


class ScreenViewTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse("screen-view")
        csrf_request = RequestFactory().get("/")
        self.token = get_token(csrf_request)
        self.client.cookies[settings.CSRF_COOKIE_NAME] = csrf_request.META["CSRF_COOKIE"]
        cookie = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = cookie
        self.payload = {
            "event_id": f"web:{uuid4()}", "sequence": 1,
            "product_id": "1005160", "raw_session_id": f"web-{cookie}",
        }
        self.clock = {
            "status": "replaying", "replay_run_id": "run-nov",
            "replay_time_utc": "2019-11-03T14:20:11.386Z",
            "updated_at_utc": "2026-12-01T05:20:11.000Z",
        }
        self.redis = self.enterContext(patch("store.screen_events.redis_client")).return_value
        self.clock_read = Mock(return_value=self.clock)
        self.observed_at = datetime(2026, 12, 7, 9, 0, 0, 123456, tzinfo=timezone.utc)
        self.redis.hmget.return_value = (None, None)
        # The external store echoes the first message and the broker's receipt.
        # Atomic writes, TTL, and races are exercised against Redis in integration.
        self.redis.eval.side_effect = self.redis_reply
        self.catalog = self.enterContext(patch("store.screen_events.cards_for_product_ids"))
        self.card = {
            "id": "1005160", "category_id": "2053013555631882655",
            "category_code": "electronics.smartphone", "brand": "xiaomi",
            "price": None, "source_price": 0.0,
        }
        self.catalog.return_value = {self.card["id"]: self.card}
        self.producer = self.enterContext(patch("store.screen_events.behavior_producer")).return_value
        self.delivery = self.producer.send.return_value
        self.delivery.get.return_value = SimpleNamespace(topic="rec_behavior", partition=2, offset=41)

    def redis_reply(self, script, count, key, *args):
        if script == READ_CLOCK:
            fields = self.clock_read()
            return [[str(int(self.observed_at.timestamp())), str(self.observed_at.microsecond)],
                    [value for pair in fields.items() for value in pair]]
        wire, arg = args
        return (wire, None) if script == PIN_MESSAGE else arg

    def post_event(self, **changes):
        return self.client.post(
            self.url, data={**self.payload, **changes}, content_type="application/json",
            HTTP_X_CSRFTOKEN=self.token,
        )

    def test_replay_and_operator_pause_use_pinned_time_source_values_and_broker_position(self):
        for status in ("replaying", "operator_paused"):
            with self.subTest(status=status):
                self.clock_read.reset_mock()
                self.clock_read.return_value = {**self.clock, "status": status}
                self.redis.eval.reset_mock()
                before = datetime.now(timezone.utc)
                response = self.post_event()
                after = datetime.now(timezone.utc)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    "event_id": self.payload["event_id"], "sequence": 1, "topic": "rec_behavior",
                    "replay_run_id": "run-nov", "partition": 2, "offset": 41,
                })
                self.clock_read.assert_called_once_with()
                clock_calls = [call.args for call in self.redis.eval.call_args_list if call.args[0] == READ_CLOCK]
                self.assertEqual(clock_calls, [(READ_CLOCK, 1, CURRENT_CLOCK_KEY)])
                self.redis.hgetall.assert_not_called()
                self.redis.time.assert_not_called()
                at = datetime.fromisoformat(self.clock["replay_time_utc"])
                self.catalog.assert_called_with(at, ["1005160"])
                topic, = self.producer.send.call_args.args
                args = self.producer.send.call_args.kwargs
                self.assertEqual(topic, "rec_behavior")
                self.assertEqual(args["key"].decode(), self.payload["raw_session_id"])
                message = json.loads(args["value"])
                produced = datetime.fromisoformat(message.pop("produced_at"))
                self.assertLessEqual(before.replace(microsecond=before.microsecond // 1000 * 1000), produced)
                self.assertLessEqual(produced, after)
                self.assertEqual(message, {
                    **self.payload, "schema_version": "2", "source": "web", "event_type": "view",
                    "replay_run_id": "run-nov", "occurred_at": self.clock["replay_time_utc"],
                    "replay_clock_at": self.clock["replay_time_utc"], "user_id": None,
                    "source_file": None, "source_row": None, "category_id": "2053013555631882655",
                    "category_code": "electronics.smartphone", "brand": "xiaomi", "price": 0.0,
                })

    def test_no_replay_uses_live_topic_and_current_utc(self):
        self.clock_read.return_value = {"status": "no_replay", "updated_at_utc": self.clock["updated_at_utc"]}
        self.delivery.get.return_value = SimpleNamespace(topic="rec_behavior_live", partition=1, offset=0)
        before = datetime.now(timezone.utc).replace(microsecond=0)
        response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["topic"], "rec_behavior_live")
        self.assertIsNone(response.json()["replay_run_id"])
        self.assertEqual(self.producer.send.call_args.args, ("rec_behavior_live",))
        message = json.loads(self.producer.send.call_args.kwargs["value"])
        self.assertEqual(message["occurred_at"], message["replay_clock_at"])
        self.assertIsNone(message["replay_run_id"])
        self.assertLessEqual(before, datetime.fromisoformat(message["occurred_at"]))
        self.assertLessEqual(datetime.fromisoformat(message["occurred_at"]), datetime.now(timezone.utc))

    @patch.dict(os.environ, SCREEN_BEHAVIOR_SCOPE="live")
    def test_live_scope_routes_screen_views_independently_of_replay(self):
        self.clock_read.return_value = {**self.clock, "status": "waiting_daily_batch"}
        self.delivery.get.return_value = SimpleNamespace(topic="rec_behavior_live", partition=1, offset=0)
        response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.catalog.assert_called_once_with(self.observed_at, ["1005160"])
        self.assertEqual(self.producer.send.call_args.args, ("rec_behavior_live",))
        message = json.loads(self.producer.send.call_args.kwargs["value"])
        self.assertIsNone(message["replay_run_id"])
        self.assertEqual(message["occurred_at"], "2026-12-07T09:00:00.123Z")
        self.assertEqual(message["replay_clock_at"], message["occurred_at"])

    @patch.dict(os.environ, SCREEN_BEHAVIOR_SCOPE="invalid")
    def test_invalid_scope_blocks_screen_views_before_publishing(self):
        self.assertEqual(self.post_event().status_code, 503)
        self.producer.send.assert_not_called()
        self.catalog.assert_not_called()

    def test_clock_failure_malformed_values_and_daily_batch_do_not_publish(self):
        invalid = (
            {"status": "unrecognized"},
            {**self.clock, "replay_run_id": ""},
            {**self.clock, "replay_time_utc": "not a date"},
            {**self.clock, "replay_time_utc": "2019-11-03T14:20:11"},
            {**self.clock, "replay_time_utc": "2019-11-03T14:20:11+09:00"},
            {**self.clock, "status": "waiting_daily_batch"},
        )
        for fields in invalid:
            with self.subTest(fields=fields):
                self.clock_read.return_value = fields
                self.assertEqual(self.post_event().status_code, 503)
        self.clock_read.side_effect = RedisConnectionError()
        self.assertEqual(self.post_event().status_code, 503)
        self.producer.send.assert_not_called()
        self.catalog.assert_not_called()

    def test_rejects_mismatched_or_missing_session_and_missing_csrf(self):
        self.assertEqual(self.post_event(raw_session_id=f"web-{uuid4()}").status_code, 403)
        without_csrf = self.client.post(self.url, data=self.payload, content_type="application/json")
        self.assertEqual(without_csrf.status_code, 403)
        del self.client.cookies[SESSION_COOKIE]
        self.assertEqual(self.post_event().status_code, 403)
        self.redis.eval.assert_not_called()
        self.producer.send.assert_not_called()

    def test_invalid_requests_do_not_read_clock_or_publish(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        for body, mime, status in (("invalid", "text/plain", 415), ("{", "application/json", 400)):
            with self.subTest(body=body):
                response = self.client.post(self.url, body, content_type=mime, HTTP_X_CSRFTOKEN=self.token)
                self.assertEqual(response.status_code, status)
        for field in ({"sequence": 0}, {"sequence": True}, {"product_id": 55},
                      {"product_id": str(2**63)}, {"event_id": "not-a-web-event"}, {"price": 999}):
            with self.subTest(field=field):
                self.assertEqual(self.post_event(**field).status_code, 400)
        self.redis.eval.assert_not_called()
        self.producer.send.assert_not_called()

    def test_unknown_product_or_incomplete_catalog_data_does_not_publish(self):
        self.catalog.return_value = {}
        self.assertEqual(self.post_event().status_code, 404)
        for field in ("category_id", "source_price"):
            with self.subTest(field=field):
                self.catalog.return_value = {self.card["id"]: {**self.card, field: None}}
                self.assertEqual(self.post_event().status_code, 422)
        self.producer.send.assert_not_called()

    def test_ack_timeout_returns_no_success_and_retry_keeps_original_message(self):
        self.delivery.get.side_effect = KafkaTimeoutError()
        failed = self.post_event()
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("offset", failed.json())
        first_wire = self.producer.send.call_args.kwargs["value"]
        self.redis.hmget.return_value = (first_wire.decode(), None)
        self.clock_read.return_value = {**self.clock, "replay_time_utc": "2019-11-03T14:20:50Z"}
        self.delivery.get.side_effect = None
        retried = self.post_event()
        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.json()["offset"], 41)
        self.assertEqual(self.producer.send.call_args.kwargs["value"], first_wire)
        self.catalog.assert_called_once()
        self.redis.hmget.return_value = (first_wire.decode(), json.dumps(retried.json()))
        self.assertEqual(self.post_event().json(), retried.json())
        self.assertEqual(self.producer.send.call_count, 2)

    @patch.dict(os.environ, LIVE_VIEW_RECEIPT_LOOKUP="1")
    def test_live_retry_requires_exact_receipt_and_blocks_on_lookup_failure(self):
        self.clock_read.return_value = {}
        self.delivery.get.return_value = SimpleNamespace(topic="rec_behavior_live", partition=1, offset=3)
        self.assertEqual(self.post_event().status_code, 200)
        wire = self.producer.send.call_args.kwargs["value"].decode()
        self.redis.hmget.return_value = (wire, None)
        with patch("store.screen_events.find_live_view") as find:
            self.assertEqual(self.post_event(sequence=2).status_code, 409)
            find.assert_not_called()
            find.side_effect = KafkaTimeoutError()
            self.assertEqual(self.post_event().status_code, 503)
            find.side_effect = None
            find.return_value = self.delivery.get.return_value
            self.assertEqual(self.post_event().json()["offset"], 3)
        self.producer.send.assert_called_once()

    def test_reused_event_id_with_a_different_product_or_sequence_returns_conflict(self):
        self.assertEqual(self.post_event().status_code, 200)
        wire = self.producer.send.call_args.kwargs["value"].decode()
        self.redis.hmget.return_value = (wire, None)
        for change in ({"product_id": "1004741"}, {"sequence": 2}):
            with self.subTest(change=change):
                self.assertEqual(self.post_event(**change).status_code, 409)
        self.producer.send.assert_called_once()


    def test_session_mismatch_has_an_event_bound_code_before_admission(self):
        payload = {**self.payload, "raw_session_id": f"web-{uuid4()}"}
        with patch("store.screen_events.admit_behavior") as admit:
            for route in ("screen-view", "screen-cart"):
                with self.subTest(route=route):
                    response = self.client.post(reverse(route), payload, content_type="application/json",
                                                HTTP_X_CSRFTOKEN=self.token)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {"error": "화면 세션을 확인해 주세요.",
                        "code": "session_mismatch", "event_id": payload["event_id"]})
            admit.assert_not_called()
        self.redis.eval.assert_not_called()
        self.producer.send.assert_not_called()

    def test_recoverable_session_and_csrf_errors_have_no_permanent_code(self):
        for cookie in (None, "not-a-session"):
            with self.subTest(cookie=cookie):
                if cookie is None:
                    self.client.cookies.pop(SESSION_COOKIE, None)
                else:
                    self.client.cookies[SESSION_COOKIE] = cookie
                response = self.post_event()
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("code", response.json())
        self.client.cookies[SESSION_COOKIE] = self.payload["raw_session_id"][4:]
        response = self.client.post(self.url, self.payload, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "csrf_rejected")
        with patch("store.screen_events.guest_id", return_value=None):
            response = self.client.post(reverse("screen-cart"), self.payload,
                content_type="application/json", HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("code", response.json())
        self.producer.send.assert_not_called()

    def test_purchase_session_mismatch_does_not_claim_a_permanent_purchase_failure(self):
        payload = {"checkout_id": str(uuid4()), "raw_session_id": f"web-{uuid4()}",
                   "mode": "direct", "cart_revision": None,
                   "items": [{"event_id": self.payload["event_id"], "sequence": 1,
                              "product_id": self.payload["product_id"], "quantity": 1}]}
        with patch("store.screen_events.admit_behavior") as admit:
            response = self.client.post(reverse("screen-purchase"), payload,
                content_type="application/json", HTTP_X_CSRFTOKEN=self.token)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("code", response.json())
            admit.assert_not_called()


    def test_csrf_refresh_restores_cookie_and_retries_without_creating_guest(self):
        original_session = self.client.cookies[SESSION_COOKIE].value
        self.client.cookies.pop(settings.CSRF_COOKIE_NAME)
        failed = self.client.post(self.url, self.payload, content_type="application/json")
        self.assertEqual(failed.status_code, 403)
        self.assertEqual(failed.json()["code"], "csrf_rejected")
        self.producer.send.assert_not_called()
        refreshed = self.client.get(reverse("screen-csrf"), HTTP_X_WEB_SESSION=self.payload["raw_session_id"])
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json(), {"raw_session_id": self.payload["raw_session_id"]})
        self.assertIn("no-store", refreshed["Cache-Control"])
        self.assertEqual(set(refreshed.cookies), {settings.CSRF_COOKIE_NAME})
        self.assertEqual(self.client.cookies[SESSION_COOKIE].value, original_session)
        self.assertNotIn("guest_id", self.client.session)
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        response = self.client.post(self.url, self.payload, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["event_id"], self.payload["event_id"])
        self.producer.send.assert_called_once()

    def test_csrf_refresh_rejects_missing_or_changed_analysis_session_without_setting_cookies(self):
        for cookie in (None, "invalid", str(uuid4())):
            with self.subTest(cookie=cookie):
                if cookie is None:
                    self.client.cookies.pop(SESSION_COOKIE, None)
                else:
                    self.client.cookies[SESSION_COOKIE] = cookie
                response = self.client.get(reverse("screen-csrf"), HTTP_X_WEB_SESSION=self.payload["raw_session_id"])
                self.assertEqual(response.status_code, 403)
                self.assertFalse(response.cookies)
        self.producer.send.assert_not_called()

    def test_csrf_refresh_rejects_missing_session_header_and_post(self):
        self.assertEqual(self.client.get(reverse("screen-csrf")).status_code, 403)
        response = self.client.post(reverse("screen-csrf"), HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(response.status_code, 405)


@patch.dict(os.environ, KAFKA_BOOTSTRAP_SERVERS="localhost:9092")
class ReceiptLookupTests(SimpleTestCase):
    def setUp(self):
        from . import screen_events as view
        self.view = view
        self.message = {"produced_at": "2026-12-30T08:03:24.062Z", "raw_session_id": "sample"}
        self.factory = self.enterContext(patch("store.screen_events.KafkaConsumer"))
        self.reader = self.factory.return_value
        self.partition = view.TopicPartition("rec_behavior_live", 1)
        self.reader.partitions_for_topic.return_value = {1}
        self.reader.end_offsets.return_value = {self.partition: 10}
        self.reader.offsets_for_times.return_value = {self.partition: SimpleNamespace(offset=7)}

    def lookup(self):
        return self.view.find_live_view(self.message, "wire", self.view.monotonic() + 2)

    def test_requires_both_session_and_exact_body_without_committing(self):
        matching = SimpleNamespace(key=b"sample", value=b"wire", offset=9)
        self.reader.poll.return_value = {self.partition: [
            SimpleNamespace(key=b"other", value=b"wire", offset=7),
            SimpleNamespace(key=b"sample", value=b"different", offset=8), matching]}
        self.assertIs(self.lookup(), matching)
        self.assertIsNone(self.factory.call_args.kwargs["group_id"])
        self.assertFalse(self.factory.call_args.kwargs["enable_auto_commit"])
        self.reader.commit.assert_not_called()
        self.reader.close.assert_called_once_with(autocommit=False, timeout_ms=100)

    def test_partial_offset_response_cannot_authorize_a_resend(self):
        self.reader.offsets_for_times.return_value = {}
        with self.assertRaises(self.view.ScreenUnavailable):
            self.lookup()
        self.reader.close.assert_called_once()

    def test_absence_requires_consuming_the_snapshot(self):
        self.reader.poll.return_value = {}
        self.reader.position.side_effect = [8, 10]
        self.assertIsNone(self.lookup())
        self.assertEqual(self.reader.poll.call_count, 2)
