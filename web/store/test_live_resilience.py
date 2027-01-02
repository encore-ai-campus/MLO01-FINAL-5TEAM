import os
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from kafka.errors import KafkaTimeoutError
from redis.exceptions import ConnectionError, TimeoutError

from . import screen_events as events
from . import test_screen_events as fixtures


class LiveResilienceTests(SimpleTestCase):
    setUp = fixtures.ScreenViewTests.setUp
    redis_reply = fixtures.ScreenViewTests.redis_reply
    post_event = fixtures.ScreenViewTests.post_event

    def test_transient_clock_timeout_before_publication(self):
        self.clock_read.side_effect = [TimeoutError(), self.clock]
        self.assertEqual(self.post_event().status_code, 200)
        self.assertEqual(self.clock_read.call_count, 2)
        self.producer.send.assert_called_once()

    def test_lost_lease_response_reuses_owner_and_body(self):
        attempts = []

        def lose_first(script, *args):
            if script == events.PIN_MESSAGE:
                attempts.append(args)
                if len(attempts) == 1:
                    raise ConnectionError()
            return self.redis_reply(script, *args)

        self.redis.eval.side_effect = lose_first
        self.assertEqual(self.post_event().status_code, 200)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.producer.send.assert_called_once()

    def test_lost_receipt_write_response_does_not_send_again(self):
        attempts = []

        def lose_first(script, *args):
            if script == events.SAVE_ACK:
                attempts.append(args)
                if len(attempts) == 1:
                    raise TimeoutError()
            return self.redis_reply(script, *args)

        self.redis.eval.side_effect = lose_first
        self.assertEqual(self.post_event().status_code, 200)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.producer.send.assert_called_once()

    @patch.dict(os.environ, LIVE_VIEW_RECEIPT_LOOKUP="1")
    def test_slow_ack_returns_verified_record_without_second_send(self):
        self.clock_read.return_value = {}
        self.delivery.get.side_effect = KafkaTimeoutError()
        self.delivery.is_done = False
        receipt = SimpleNamespace(topic="rec_behavior_live", partition=3, offset=92)
        with patch.object(events, "find_live_view", return_value=receipt) as lookup:
            response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["offset"], 92)
        self.assertEqual(lookup.call_args.args[1].encode(), self.producer.send.call_args.kwargs["value"])
        self.producer.send.assert_called_once()

    @patch.dict(os.environ, LIVE_VIEW_RECEIPT_LOOKUP="1")
    def test_inconclusive_probe_waits_for_original_send_only(self):
        self.clock_read.return_value = {}
        self.delivery.is_done = False
        self.delivery.get.side_effect = [KafkaTimeoutError(), self.delivery.get.return_value]
        with patch.object(events, "find_live_view", side_effect=KafkaTimeoutError()):
            response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.producer.send.assert_called_once()
        self.assertEqual(self.delivery.get.call_count, 2)

    @patch.dict(os.environ, LIVE_VIEW_RECEIPT_LOOKUP="1")
    def test_terminal_failure_after_readback_retires_only_stalled_producer(self):
        self.clock_read.return_value = {}
        self.delivery.get.side_effect = KafkaTimeoutError()
        self.delivery.is_done = False
        with patch.dict(events._clients, {True: [self.producer, 0]}), patch.object(events, "_retire") as retire:
            with patch.object(events, "find_live_view", return_value=self.delivery.get.return_value):
                self.assertEqual(self.post_event().status_code, 200)
            retire.submit.assert_not_called()
            callback = self.delivery.add_errback.call_args.args[0]
            callback(KafkaTimeoutError())
            self.assertNotIn(True, events._clients)
            replacement = object()
            events._clients[True] = [replacement, 0]
            callback(KafkaTimeoutError())
            retire.submit.assert_called_once_with(events._drain, self.producer)
            self.assertIs(events._clients[True][0], replacement)
