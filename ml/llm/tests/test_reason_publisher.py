"""Validate the public publisher interface without importing backend infrastructure."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import sys


class PublisherChecks(TestCase):
    def test_clock_and_generator_are_delegated_unchanged(self):
        from ml.llm.reason_worker import publisher
        client, day, sources, generate, clock = [Mock() for _ in range(5)]
        pub = Mock()
        with patch.dict(sys.modules, {"data08": SimpleNamespace(publish_home_reasons=pub)}):
            send = publisher(client, clock)
            send(day, [], sources=sources, generate=generate)
        pub.Batch.assert_called_once_with(generate, clock)
        pub.publish.assert_called_once_with(client, day, [], sources=sources, batch=pub.Batch.return_value)
        clock.assert_not_called()
