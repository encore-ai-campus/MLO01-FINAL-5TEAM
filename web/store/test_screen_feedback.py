import json
import os
from datetime import datetime, timezone
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.conf import settings
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse
from kafka.errors import KafkaTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError

from . import screen_feedback
from .recommendations import recommendation_screen_token
from .replay_clock import CURRENT_CLOCK_KEY, READ_CLOCK, ReplayClock
from .screen_events import PIN_MESSAGE, SAVE_ACK, SESSION_COOKIE


class ScreenFeedbackTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.impression_url = reverse("screen-impression")
        self.click_url = reverse("screen-click")
        csrf_request = RequestFactory().get("/")
        self.token = get_token(csrf_request)
        self.client.cookies[settings.CSRF_COOKIE_NAME] = csrf_request.META["CSRF_COOKIE"]
        cookie = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = cookie
        self.raw_session_id = f"web-{cookie}"
        self.impression_id = str(uuid4())
        self.impression_payload = {
            "log_id": self.impression_id,
            "impression_id": self.impression_id,
            "request_id": str(uuid4()),
            "raw_session_id": self.raw_session_id,
            "prediction_id": "pred-001",
            "product_id": "1005160",
            "position": 2,
            "rec_model_version": "rec-2026.12.01-1",
            "is_fallback": False,
            "feature_revision": "run-nov:2:41",
            "feature_as_of_at": "2019-11-03T00:00:00Z",
            "feature_read_at": "2019-11-03T14:20:11.386000+00:00",
            "interest_day_revisions": {"2019-11-03": {"run_id": "run-nov", "revision": 2}},
            "interest7d_as_of_at": "2019-11-03T00:00:00Z",
        }
        self.click_payload = {
            "log_id": str(uuid4()),
            "impression_id": self.impression_id,
            "request_id": self.impression_payload["request_id"],
            "raw_session_id": self.raw_session_id,
            "product_id": "1005160",
            "position": 2,
        }
        self.clock = {
            "status": "replaying",
            "replay_run_id": "run-nov",
            "replay_time_utc": "2019-11-03T14:20:11.386Z",
            "updated_at_utc": "2026-12-01T05:20:11.000Z",
        }
        self.redis = self.enterContext(patch("store.screen_feedback.redis_client")).return_value
        self.clock_read = Mock(return_value=self.clock)
        self.observed_at = datetime(2026, 12, 7, 9, 0, 0, 123456, tzinfo=timezone.utc)
        self.redis.hmget.return_value = (None, None)
        # Real Redis owns atomicity/expiry; these endpoint tests control its replies.
        self.publish_reply = (
            lambda script, count, key, wire, arg: (wire, None) if script == PIN_MESSAGE else arg
        )
        self.redis.eval.side_effect = self.redis_reply
        self.producer = self.enterContext(patch("store.screen_feedback.behavior_producer")).return_value
        self.delivery = self.producer.send.return_value
        self.delivery.get.return_value = SimpleNamespace(topic="rec_feedback", partition=1, offset=9)

    def redis_reply(self, script, count, key, *args):
        if script == READ_CLOCK:
            fields = self.clock_read()
            return [[str(int(self.observed_at.timestamp())), str(self.observed_at.microsecond)],
                    [value for pair in fields.items() for value in pair]]
        return self.publish_reply(script, count, key, *args)

    def pinned_envelope(self):
        return next(call.args[3] for call in self.redis.eval.call_args_list if call.args[0] == PIN_MESSAGE)

    def post_json(self, url, payload):
        return self.client.post(
            url,
            data=payload,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.token,
        )

    def home_result(self, *, marker=True, slot=10, fallback=False, popular=False, screen="home"):
        guest = uuid4()
        browser = self.raw_session_id[4:]
        token = recommendation_screen_token(SimpleNamespace(web_session_id=browser, GET={}), guest, screen)
        headers = {"HTTP_X_RECOMMENDATION_CONTEXT": token,
                   "HTTP_X_ACTION_CHECKPOINT": json.dumps({"pending": False, "last_action_position": None})}
        if popular:
            headers.update(HTTP_X_RECOMMENDATION_MODE="popular", HTTP_X_RECOMMENDATION_PURPOSE="home_popular")
        ids = [str(1005150 + n) for n in range(1, 11)]
        items = [{"item_id": pid, "price": 2, "personalization_sources": ["session_interest"]} for pid in ids]
        if marker is not None:
            items[slot - 1]["is_exploration"] = marker
        result = {"request_id": self.impression_payload["request_id"], "recommendations": ids, "items": items,
                  "is_fallback": fallback, "recommendation_basis": "personalized",
                  "rec_model_version": self.impression_payload["rec_model_version"]}
        clock = ReplayClock(self.clock["status"], self.clock["replay_run_id"],
                            datetime.fromisoformat(self.clock["replay_time_utc"]))
        with patch.dict(os.environ, REDIS_URL="redis://fixture"), \
                patch("store.recommendations.read_clock", return_value=clock), \
                patch("store.recommendations.guest_id", return_value=guest), \
                patch("store.recommendations.cards_for_product_ids", return_value={}), \
                patch("store.recommendations.apply_display_names"), \
                patch("store.recommendations.internal_request", return_value=result):
            response = self.client.get(reverse("recommendations"), **headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["items"]

    def draw_payloads(self):
        cards = self.home_result()
        self.assertTrue(all("is_exploration" not in card and "exploration_token" not in card for card in cards[:9]))
        drawn = cards[9]
        self.assertIs(drawn["is_exploration"], True)
        self.assertEqual(drawn["item_id"], self.impression_payload["product_id"])
        fields = {key: drawn[key] for key in ("is_exploration", "impression_id", "exploration_token")}
        return ({**self.impression_payload, **fields, "position": 10, "log_id": drawn["impression_id"]},
                {**self.click_payload, **fields, "position": 10})

    def test_skipped_non_home_and_fallback_never_mark_cards(self):
        with patch.dict(os.environ):
            os.environ.pop("REC_HOME_EXPLORATION_ENABLED", None)
            self.assertNotIn("is_exploration", self.home_result(marker=None)[9])
        with patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="1"):
            for case in ({"fallback": True}, {"marker": None}, {"marker": False}, {"marker": 1},
                         {"slot": 9}, {"popular": True}, {"screen": "catalog"}):
                with self.subTest(**case):
                    for card in self.home_result(**case):
                        self.assertTrue(card.keys().isdisjoint({"impression_id", "is_exploration", "exploration_token"}))
            for url, body in ((self.impression_url, self.impression_payload), (self.click_url, self.click_payload)):
                self.assertEqual(self.post_json(url, {**body, "position": 10}).status_code, 200)
                event = json.loads(self.producer.send.call_args.kwargs["value"])
                self.assertEqual(event["schema_version"], "2")
                self.assertEqual(event["impression_id"], body["impression_id"])
                self.assertNotIn("is_exploration", event)

    @patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="1")
    def test_draw_requires_active_or_paused_replay(self):
        for status, run in (("no_replay", None), ("waiting_daily_batch", "run-nov")):
            with self.subTest(status=status), patch.dict(self.clock, status=status, replay_run_id=run):
                self.assertNotIn("exploration_token", self.home_result()[9].keys())
        with patch.dict(self.clock, status="operator_paused"):
            self.assertIn("exploration_token", self.home_result()[9])

    @patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="1")
    def test_draw_is_signed_and_published_as_v3_for_both_logs_including_retry(self):
        impression, click = self.draw_payloads()
        for kind, url, body in (("impression", self.impression_url, impression), ("click", self.click_url, click)):
            with self.subTest(kind=kind):
                self.redis.eval.reset_mock()
                self.redis.hmget.return_value = (None, None)
                response = self.post_json(url, body)
                self.assertEqual(response.status_code, 200)
                event = json.loads(self.producer.send.call_args.kwargs["value"])
                self.assertEqual(event["schema_version"], "3")
                self.assertEqual(event["rec_model_version"], impression["rec_model_version"])
                self.assertIs(event["is_exploration"], True)
                self.assertEqual(event["log_type"], kind)
                self.assertEqual(event["log_id"], body["log_id"])
                self.assertIsNone(event["user_id"])
                self.assertIs(event["is_fallback"], False if kind == "impression" else None)
                self.assertEqual(event["impression_id"], None if kind == "impression" else impression["log_id"])
                for key in ("raw_session_id", "request_id", "position", "product_id"):
                    self.assertEqual(event[key], impression[key])
                wire = self.pinned_envelope()
                self.assertNotIn("exploration_token", wire)
                self.redis.hmget.return_value = (wire, json.dumps(response.json()))
                self.assertEqual(self.post_json(url, body).json(), response.json())
        self.assertEqual(self.producer.send.call_count, 2)

    @patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="0")
    def test_disabled_web_keeps_old_api_draw_and_previously_signed_feedback(self):
        # An older API can still return a draw without the opt-in header.
        self.assertIn("exploration_token", self.home_result()[9])
        with patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="1"):
            impression, click = self.draw_payloads()
        for url, body in ((self.impression_url, impression), (self.click_url, click)):
            self.assertEqual(self.post_json(url, body).status_code, 200)
            message = json.loads(self.producer.send.call_args.kwargs["value"])
            self.assertEqual(message["schema_version"], "3")
            self.assertIs(message["is_exploration"], True)
            self.assertEqual(message["rec_model_version"], impression["rec_model_version"])
            self.assertEqual(message["impression_id"], None if body is impression else impression["log_id"])
        self.assertEqual(self.producer.send.call_count, 2)

    @patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="1")
    def test_forged_or_stale_draw_never_reaches_kafka(self):
        impression, click = self.draw_payloads()
        for url, body in ((self.impression_url, impression), (self.click_url, click)):
            self.assertEqual(self.post_json(url, {**body, "rec_model_version": "another-model"}).status_code, 400)
        for url, body in ((self.impression_url, impression), (self.click_url, click)):
            for change in ({"is_exploration": False}, {"is_exploration": 1}, {"is_exploration": None},
                           {"exploration_token": "invalid"}, {"position": 9}, {"product_id": "42"},
                           {"request_id": "other"}, {"schema_version": "3"}):
                with self.subTest(url=url, change=change):
                    self.assertEqual(self.post_json(url, {**body, **change}).status_code, 400)
            for key in ("is_exploration", "exploration_token"):
                self.assertEqual(self.post_json(url, {k: v for k, v in body.items() if k != key}).status_code, 400)
            with patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED="0"):
                self.assertEqual(self.post_json(url, {**body, "exploration_token": "invalid"}).status_code, 400)
        for change in ({"rec_model_version": "other"}, {"is_fallback": True}):
            self.assertEqual(self.post_json(self.impression_url, {**impression, **change}).status_code, 400)
        self.assertEqual(self.post_json(self.click_url, {**click, "impression_id": str(uuid4())}).status_code, 400)
        self.clock_read.return_value = {**self.clock, "replay_run_id": "other"}
        self.assertEqual(self.post_json(self.click_url, click).status_code, 400)
        self.clock_read.return_value = self.clock
        browser = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = browser
        self.assertEqual(self.post_json(self.click_url, {**click, "raw_session_id": f"web-{browser}"}).status_code, 400)
        self.producer.send.assert_not_called()

    def test_impression_publishes_v2_record_under_replaying_and_paused_clocks(self):
        for status in ("replaying", "operator_paused"):
            with self.subTest(status=status):
                self.clock_read.return_value = {**self.clock, "status": status}
                self.redis.eval.reset_mock()
                before = datetime.now(timezone.utc)
                response = self.post_json(self.impression_url, self.impression_payload)
                after = datetime.now(timezone.utc)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    "log_id": self.impression_id,
                    "log_type": "impression",
                    "replay_run_id": "run-nov",
                    "topic": "rec_feedback",
                    "partition": 1,
                    "offset": 9,
                })
                clock_calls = [call.args for call in self.redis.eval.call_args_list if call.args[0] == READ_CLOCK]
                self.assertEqual(clock_calls, [(READ_CLOCK, 1, CURRENT_CLOCK_KEY)])
                self.redis.hgetall.assert_not_called()
                self.redis.time.assert_not_called()
                topic, = self.producer.send.call_args.args
                kwargs = self.producer.send.call_args.kwargs
                self.assertEqual(topic, "rec_feedback")
                self.assertEqual(kwargs["key"].decode(), self.raw_session_id)
                message = json.loads(kwargs["value"])
                produced = datetime.fromisoformat(message.pop("produced_at"))
                self.assertLessEqual(before.replace(microsecond=before.microsecond // 1000 * 1000), produced)
                self.assertLessEqual(produced, after)
                self.assertEqual(message, {
                    "schema_version": "2",
                    "log_id": self.impression_id,
                    "log_type": "impression",
                    "request_id": self.impression_payload["request_id"],
                    "source": "web",
                    "replay_run_id": "run-nov",
                    "occurred_at": self.clock["replay_time_utc"],
                    "replay_clock_at": self.clock["replay_time_utc"],
                    "user_id": None,
                    "raw_session_id": self.raw_session_id,
                    "impression_id": self.impression_id,
                    "prediction_id": "pred-001",
                    "product_id": "1005160",
                    "position": 2,
                    "rec_model_version": "rec-2026.12.01-1",
                    "is_fallback": False,
                    "feature_revision": "run-nov:2:41",
                    "feature_as_of_at": "2019-11-03T00:00:00Z",
                    "feature_read_at": "2019-11-03T14:20:11.386000+00:00",
                    "interest_day_revisions": {"2019-11-03": {"run_id": "run-nov", "revision": 2}},
                    "interest7d_as_of_at": "2019-11-03T00:00:00Z",
                })

    def test_click_publishes_v2_record_with_null_impression_only_fields(self):
        response = self.post_json(self.click_url, self.click_payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["log_type"], "click")
        message = json.loads(self.producer.send.call_args.kwargs["value"])
        self.assertEqual(message["schema_version"], "2")
        self.assertEqual(message["log_type"], "click")
        self.assertEqual(message["log_id"], self.click_payload["log_id"])
        self.assertEqual(message["impression_id"], self.impression_id)
        self.assertEqual(message["request_id"], self.impression_payload["request_id"])
        self.assertEqual(message["product_id"], "1005160")
        self.assertEqual(message["position"], 2)
        for nullable in (
            "prediction_id",
            "rec_model_version",
            "is_fallback",
            "feature_revision",
            "feature_as_of_at",
            "feature_read_at",
            "interest_day_revisions",
            "interest7d_as_of_at",
        ):
            self.assertIsNone(message[nullable])

    def test_no_replay_uses_live_utc_on_rec_feedback(self):
        self.clock_read.return_value = {"status": "no_replay", "updated_at_utc": self.clock["updated_at_utc"]}
        before = datetime.now(timezone.utc).replace(microsecond=0)
        response = self.post_json(self.click_url, self.click_payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.producer.send.call_args.args, ("rec_feedback",))
        message = json.loads(self.producer.send.call_args.kwargs["value"])
        self.assertIsNone(message["replay_run_id"])
        self.assertEqual(message["occurred_at"], message["replay_clock_at"])
        self.assertLessEqual(before, datetime.fromisoformat(message["occurred_at"]))

    def test_daily_batch_redis_or_kafka_failure_returns_503(self):
        self.clock_read.return_value = {**self.clock, "status": "waiting_daily_batch"}
        res_batch = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(res_batch.status_code, 503)
        self.assertEqual(res_batch["Retry-After"], "1")

        self.clock_read.side_effect = RedisConnectionError()
        self.assertEqual(self.post_json(self.click_url, self.click_payload).status_code, 503)
        self.producer.send.assert_not_called()

        self.clock_read.side_effect = None
        self.clock_read.return_value = self.clock
        self.delivery.get.side_effect = KafkaTimeoutError()
        self.assertEqual(self.post_json(self.impression_url, self.impression_payload).status_code, 503)

    def test_retransmission_returns_saved_ack_without_a_second_kafka_send(self):
        first = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(first.status_code, 200)
        wire = self.pinned_envelope()
        self.redis.hmget.return_value = (wire, json.dumps(first.json()))
        self.clock_read.return_value = {**self.clock, "replay_time_utc": "2019-11-03T14:25:00Z"}

        retried = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.json(), first.json())
        self.producer.send.assert_called_once()
        writes = [call for call in self.redis.eval.call_args_list if call.args[0] != READ_CLOCK]
        self.assertEqual(len(writes), 2)

    def test_retry_after_broker_failure_keeps_first_wire_and_same_log_id(self):
        self.delivery.get.side_effect = KafkaTimeoutError()
        failed = self.post_json(self.click_url, self.click_payload)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed["Retry-After"], "1")
        envelope = self.pinned_envelope()
        first_message = self.producer.send.call_args.kwargs["value"]
        self.redis.hmget.return_value = (envelope, None)
        self.clock_read.return_value = {**self.clock, "replay_time_utc": "2019-11-03T14:25:00Z"}
        self.delivery.get.side_effect = None

        retried = self.post_json(self.click_url, self.click_payload)
        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.json()["log_id"], self.click_payload["log_id"])
        self.assertEqual(self.producer.send.call_args.kwargs["value"], first_message)
        # The test cannot claim a failed broker ACK means the first send was uncommitted.
        self.assertEqual(self.producer.send.call_count, 2)

    def test_reused_log_id_rejects_changed_payload_kind_user_run_and_topic(self):
        first = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(first.status_code, 200)
        wire = self.pinned_envelope()
        self.redis.hmget.return_value = (wire, json.dumps(first.json()))
        for changes in ({"product_id": "1004741"}, {"position": 3}, {"is_fallback": True},
                        {"request_id": "another-request"}, {"prediction_id": "another-prediction"}):
            with self.subTest(changes=changes):
                changed = self.post_json(self.impression_url, {**self.impression_payload, **changes})
                self.assertEqual(changed.status_code, 409)
        clicked = self.post_json(self.click_url, {**self.click_payload, "log_id": self.impression_id})
        self.assertEqual(clicked.status_code, 409)

        clock = ReplayClock("replaying", "run-nov", datetime.fromisoformat(self.clock["replay_time_utc"]))
        for user_id, replay_run_id, topic in (
            ("web-17", "run-nov", "rec_feedback"),
            (None, "another-run", "rec_feedback"),
            (None, "run-nov", "another_feedback"),
        ):
            with self.subTest(user_id=user_id, replay_run_id=replay_run_id, topic=topic):
                result = screen_feedback._publish_in_worker(
                    "impression", self.impression_payload, user_id,
                    ReplayClock(clock.status, replay_run_id, clock.at), topic, self.redis, monotonic() + 2,
                )
                self.assertEqual(result.status_code, 409)
        self.producer.send.assert_called_once()

    def test_busy_impression_waits_for_existing_receipt_without_resending(self):
        first = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(first.status_code, 200)
        envelope = self.pinned_envelope()
        self.redis.hmget.side_effect = [
            (envelope, None), (envelope, None), (envelope, first.content.decode()),
        ]
        self.publish_reply = lambda *args: (envelope, "busy")
        retry = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), first.json())
        self.producer.send.assert_called_once()

    def test_active_publisher_lease_returns_503_without_duplicate_send(self):
        broker_waiting, release_broker = Event(), Event()

        def wait_for_broker(timeout):
            broker_waiting.set()
            if not release_broker.wait(3):
                raise RuntimeError("Test broker was not released")
            return SimpleNamespace(topic="rec_feedback", partition=1, offset=10)

        self.delivery.get.side_effect = wait_for_broker
        clock = ReplayClock("replaying", "run-nov", datetime.fromisoformat(self.clock["replay_time_utc"]))
        first = screen_feedback._workers.submit(
            screen_feedback._publish_in_worker, "impression", self.impression_payload, None,
            clock, "rec_feedback", self.redis, monotonic() + 2,
        )
        try:
            self.assertTrue(broker_waiting.wait(2))
            envelope = self.pinned_envelope()
            self.redis.hmget.return_value = (envelope, None)
            self.publish_reply = (
                lambda script, count, key, wire, arg: (wire, "busy") if script == PIN_MESSAGE else arg
            )
            competing = self.post_json(self.impression_url, self.impression_payload)
            self.assertEqual(competing.status_code, 503)
            self.assertEqual(competing["Retry-After"], "1")
            self.producer.send.assert_called_once()
        finally:
            release_broker.set()
            completed = first.result(timeout=3)
        self.assertEqual(completed.status_code, 200)
        self.redis.hmget.return_value = (envelope, completed.content.decode())
        retried = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(retried.json(), json.loads(completed.content))
        self.producer.send.assert_called_once()

    def test_http_timeout_keeps_worker_alive_to_save_ack_for_retry(self):
        broker_waiting, release_broker, ack_saved = Event(), Event(), Event()
        saved = {}

        def wait_for_broker(timeout):
            broker_waiting.set()
            if not release_broker.wait(3):
                raise RuntimeError("Test broker was not released")
            return SimpleNamespace(topic="rec_feedback", partition=1, offset=11)

        def redis_reply(script, count, key, wire, arg):
            if script == PIN_MESSAGE:
                saved["wire"] = wire
                return wire, None
            self.assertEqual(script, SAVE_ACK)
            saved["ack"] = arg
            ack_saved.set()
            return arg

        self.delivery.get.side_effect = wait_for_broker
        self.publish_reply = redis_reply
        try:
            with patch.object(screen_feedback, "RESPONSE_SECONDS", .2):
                response = self.post_json(self.click_url, self.click_payload)
            self.assertTrue(broker_waiting.is_set())
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response["Retry-After"], "1")
            self.assertFalse(ack_saved.is_set())
        finally:
            release_broker.set()
            self.assertTrue(ack_saved.wait(3))
        self.redis.hmget.return_value = (saved["wire"], saved["ack"])
        retry = self.post_json(self.click_url, self.click_payload)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["offset"], 11)
        self.producer.send.assert_called_once()

    def test_lost_receipt_write_does_not_report_success(self):
        self.publish_reply = (
            lambda script, count, key, wire, arg: (wire, None) if script == PIN_MESSAGE else None
        )
        response = self.post_json(self.impression_url, self.impression_payload)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "1")
        self.assertNotIn("offset", response.json())
        self.producer.send.assert_called_once()

    def test_validation_content_type_and_session_checks(self):
        bad_mime = self.client.post(self.impression_url, "{}", content_type="text/plain", HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(bad_mime.status_code, 415)
        bad_json = self.client.post(self.impression_url, "{", content_type="application/json", HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(bad_json.status_code, 400)

        for bad in (
            {**self.impression_payload, "impression_id": str(uuid4())},
            {**self.impression_payload, "position": 0},
            {**self.impression_payload, "position": 11},
            {**self.impression_payload, "is_fallback": "false"},
            {**self.impression_payload, "product_id": "0123"},
            {**self.impression_payload, "feature_read_at": ""},
            {**self.impression_payload, "interest7d_as_of_at": 123},
            {**self.impression_payload, "interest_day_revisions": "bad"},
            {**self.impression_payload, "interest_day_revisions": {"2019-11-03": {"run_id": "run-nov", "revision": "2"}}},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.post_json(self.impression_url, bad).status_code, 400)

        mismatch = self.post_json(self.click_url, {**self.click_payload, "raw_session_id": f"web-{uuid4()}"})
        self.assertEqual(mismatch.status_code, 403)
        self.producer.send.assert_not_called()


    def test_session_mismatch_has_a_log_bound_code_before_admission(self):
        with patch("store.screen_feedback.admit_feedback") as admit:
            for url, original in ((self.impression_url, self.impression_payload),
                                  (self.click_url, self.click_payload)):
                with self.subTest(url=url):
                    payload = {**original, "raw_session_id": f"web-{uuid4()}"}
                    response = self.post_json(url, payload)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {"error": "화면 세션을 확인해 주세요.",
                        "code": "session_mismatch", "log_id": payload["log_id"]})
            admit.assert_not_called()
        self.producer.send.assert_not_called()

    def test_missing_cookie_and_csrf_feedback_errors_have_no_permanent_code(self):
        for cookie in (None, "not-a-session"):
            with self.subTest(cookie=cookie):
                if cookie is None:
                    self.client.cookies.pop(SESSION_COOKIE, None)
                else:
                    self.client.cookies[SESSION_COOKIE] = cookie
                response = self.post_json(self.impression_url, self.impression_payload)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("code", response.json())
        self.client.cookies[SESSION_COOKIE] = self.raw_session_id[4:]
        response = self.client.post(self.impression_url, self.impression_payload,
                                    content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "csrf_rejected")
        self.producer.send.assert_not_called()
