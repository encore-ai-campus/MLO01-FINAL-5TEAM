"""Deadline and retry checks for the real Django view and its publishing thread."""
import json
from concurrent.futures import Future, TimeoutError as FutureTimeout
from threading import Event
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from . import screen_events as events
from . import test_screen_events as fixtures


class ViewAckTests(SimpleTestCase):
    setUp = fixtures.ScreenViewTests.setUp
    post_event = fixtures.ScreenViewTests.post_event
    redis_reply = fixtures.ScreenViewTests.redis_reply

    def test_ack_after_two_seconds_and_retry_return_same_receipt(self):
        receipt = self.delivery.get.return_value

        def delayed(timeout):
            self.assertGreater(timeout, 2.1)
            Event().wait(2.1)
            return receipt

        self.delivery.get.side_effect = delayed
        first = self.post_event()
        self.assertEqual(first.status_code, 200)
        wire = self.producer.send.call_args.kwargs["value"].decode()
        self.redis.hmget.return_value = (wire, json.dumps(first.json()))
        self.assertEqual(self.post_event().json(), first.json())
        self.producer.send.assert_called_once()

    def test_busy_lease_cannot_publish_twice(self):
        original = self.redis.eval.side_effect

        def busy(script, *args):
            if script == events.PIN_MESSAGE:
                return args[2], "busy"
            return original(script, *args)

        self.redis.eval.side_effect = busy
        self.assertEqual(self.post_event().status_code, 503)
        self.producer.send.assert_not_called()

    def test_no_extension_outside_view_send(self):
        for kind, stage in (("view", "catalog"), ("view", "redis_pin"),
                            ("cart", "kafka_ack"), ("purchase", "kafka_ack")):
            token = events._progress.set({"stage": stage, "start": 0})
            try:
                job = Mock(spec=Future)
                job.done.return_value = False
                job.result.side_effect = FutureTimeout
                with patch.object(events, "monotonic", return_value=1), self.assertRaises(FutureTimeout):
                    events._wait_for_receipt(job, kind, 2)
                job.result.assert_called_once_with(timeout=1)
            finally:
                events._progress.reset(token)

