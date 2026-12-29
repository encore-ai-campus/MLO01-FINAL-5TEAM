from threading import Event
from unittest.mock import patch
from django.test import SimpleTestCase
from kafka.errors import KafkaTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError
from . import test_screen_events as fixtures


class BehaviorFailureLogTests(SimpleTestCase):
    setUp = fixtures.ScreenViewTests.setUp
    post_event = fixtures.ScreenViewTests.post_event
    redis_reply = fixtures.ScreenViewTests.redis_reply

    def check_failure(self, stage, reason):
        with self.assertLogs("store.screen_events", level="WARNING") as logs:
            response = self.post_event()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "1")
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        for part in ("status=503", "kind=view", "stage=" + stage, "reason=" + reason,
                     "event_id=" + self.payload["event_id"], "elapsed_ms="):
            self.assertIn(part, line)
        for value in (self.payload["raw_session_id"], "private-host", self.token):
            self.assertNotIn(value, line)

    def test_redis_read(self):
        self.redis.hmget.side_effect = RedisConnectionError("private-host")
        self.check_failure("redis_read", "redis")

    def test_clock_redis(self):
        self.redis.eval.side_effect = RedisConnectionError("private-host")
        self.check_failure("clock", "redis")

    def test_send(self):
        self.producer.send.side_effect = KafkaTimeoutError("private-host")
        self.check_failure("kafka_send", "kafka")

    def test_ack(self):
        self.delivery.get.side_effect = KafkaTimeoutError("private-host")
        self.check_failure("kafka_ack", "kafka")

    def test_response_deadline(self):
        with patch("store.screen_events.RESPONSE_SECONDS", 0):
            self.check_failure("identity", "deadline")

    def test_no_slot(self):
        with patch("store.screen_events._slots") as slots:
            slots.acquire.return_value = False
            self.check_failure("admission", "capacity")

    def test_success_does_not_log_failure(self):
        with self.assertNoLogs("store.screen_events", level="WARNING"):
            self.assertEqual(self.post_event().status_code, 200)


    def test_deadline_while_waiting_for_broker(self):
        release = Event()
        done = Event()

        def stalled_ack(timeout):
            release.wait(timeout)
            done.set()
            raise KafkaTimeoutError("private-host")

        self.delivery.get.side_effect = stalled_ack
        try:
            with patch("store.screen_events.RESPONSE_SECONDS", 0.25), \
                    patch("store.screen_events.VIEW_RESPONSE_LIMIT", 0.5):
                self.check_failure("kafka_ack", "deadline")
        finally:
            release.set()
        self.assertTrue(done.wait(2))
