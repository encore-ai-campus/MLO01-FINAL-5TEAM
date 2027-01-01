import unittest
from unittest.mock import Mock, patch

from confluent_kafka import KafkaError, KafkaException


class LookupTest(unittest.TestCase):
    def sample(self, first, elapsed=0.2, stopped=False):
        from conversion_request_worker import WatermarkReader
        client = Mock()
        client.get_watermark_offsets.side_effect = [first, (4, 21)]
        reader = WatermarkReader(client, "test", 2.0)
        if stopped:
            reader.stop.set()
        with patch("conversion_request_worker.monotonic", return_value=10 + elapsed):
            result = reader.lookup(2, 10)
        return result, client.get_watermark_offsets.call_args_list

    def test_transient(self):
        fault = KafkaException(KafkaError(KafkaError._TIMED_OUT))
        result, calls = self.sample(fault)
        self.assertEqual(result, (4, 21))
        self.assertLessEqual(calls[1].kwargs["timeout"], 1.81)
        self.assertEqual([a.args[0].partition for a in calls], [2, 2])

    def test_none(self):
        self.assertEqual(self.sample(None)[0], (4, 21))

    def test_full_timeout_still_retries_once(self):
        fault = KafkaException(KafkaError(KafkaError._TIMED_OUT))
        value, calls = self.sample(fault, 2.001)
        self.assertEqual(value, (4, 21))
        self.assertEqual([c.args[0].partition for c in calls], [2, 2])
        self.assertEqual(calls[0].kwargs["timeout"], 2.0)
        self.assertGreater(calls[1].kwargs["timeout"], 0)
        self.assertLessEqual(calls[1].kwargs["timeout"], 0.15)

    def test_six_unavailable_partitions_share_existing_poll_budget(self):
        from conversion_request_worker import WatermarkReader
        client = Mock()
        reader = WatermarkReader(client, "test", 2.0)
        reader.targets = {i: object() for i in range(6)}
        clock = 0.0
        attempts = []

        def wait(seconds):
            nonlocal clock
            clock += seconds
            return False

        def lookup(tp, timeout):
            attempts.append(tp.partition)
            wait(timeout + 0.001)
            raise TimeoutError()

        def pause(seconds):
            wait(seconds)
            if len(reader.snapshot()) == 6:
                reader.stop.set()

        client.get_watermark_offsets.side_effect = lookup
        reader.stop.wait = wait
        reader.wake.wait = pause
        with patch("conversion_request_worker.monotonic", side_effect=lambda: clock):
            reader.run()
        self.assertEqual(attempts, [i for i in range(6) for _ in range(2)])
        self.assertTrue(all(v[1] is None for v in reader.snapshot().values()))
        self.assertLessEqual(clock, 13.22)

    def test_stop(self):
        self.assertIsNone(self.sample(None, stopped=True)[0])

    def test_permanent(self):
        fault = KafkaException(KafkaError(KafkaError.TOPIC_AUTHORIZATION_FAILED))
        value, calls = self.sample(fault)
        self.assertEqual((value, len(calls)), (None, 1))

    def test_invalid_offset(self):
        self.assertEqual(self.sample((-1, -1))[0], (4, 21))

    def test_persistent(self):
        from conversion_request_worker import WatermarkReader
        client = Mock()
        client.get_watermark_offsets.side_effect = TimeoutError()
        reader = WatermarkReader(client, "test", 2.0)
        with patch("conversion_request_worker.monotonic", return_value=10.2):
            self.assertIsNone(reader.lookup(1, 10))
        self.assertEqual(client.get_watermark_offsets.call_count, 2)
