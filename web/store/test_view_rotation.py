from unittest.mock import Mock, patch
from django.test import SimpleTestCase
from kafka.errors import KafkaTimeoutError
from . import screen_events as events


class ViewRecovery(SimpleTestCase):
    def setUp(self):
        patcher = patch.dict(events._clients, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.other, self.old, self.new = Mock(), Mock(), Mock()
        build = patch.object(events, "_create_producer", side_effect=[self.other, self.old, self.new])
        build.start()
        self.addCleanup(build.stop)
        self.assertIs(events.behavior_producer(), self.other)
        self.assertIs(events.behavior_producer(view=True), self.old)

    def test_two_timeouts_replace_view_only(self):
        self.old.send.return_value.get.side_effect = KafkaTimeoutError()
        for _ in range(2):
            with self.assertRaises(KafkaTimeoutError):
                events._send_once(self.old, "topic", b"s", b"x", "view")
        self.assertEqual(self.old.send.call_count, 2)
        self.assertIs(events.behavior_producer(view=True), self.new)
        self.assertIs(events.behavior_producer(), self.other)
        events._send_once(self.new, "topic", b"s", b"new", "view")
        self.new.send.assert_called_once_with("topic", key=b"s", value=b"new")

    def test_success_resets_streak(self):
        self.old.send.return_value.get.side_effect = [KafkaTimeoutError(), 1, KafkaTimeoutError()]
        for i in range(3):
            try:
                events._send_once(self.old, "topic", b"s", b"x", "view")
            except KafkaTimeoutError:
                self.assertNotEqual(i, 1)
        self.assertIs(events.behavior_producer(view=True), self.old)

    def test_late_failure_cannot_retire_replacement(self):
        for _ in range(2):
            events._view_result(self.old, False)
        self.assertIs(events.behavior_producer(view=True), self.new)
        for _ in range(2):
            events._view_result(self.old, False)
        self.assertIs(events.behavior_producer(view=True), self.new)
