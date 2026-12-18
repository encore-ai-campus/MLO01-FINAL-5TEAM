"""Exercise the production metrics contract without opening sockets or joining Kafka."""

import importlib.util
import io
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from confluent_kafka import KafkaError, KafkaException, OFFSET_INVALID, TopicPartition


SOURCE = Path(__file__).resolve().parents[1] / "srcs/kubernetes/prometheus/redis_lag.py"


def load_module():
    spec = importlib.util.spec_from_file_location("redis_lag", SOURCE)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {}, clear=True), patch("confluent_kafka.Consumer") as consumer:
        spec.loader.exec_module(module)
        consumer.assert_not_called()
    return module


class RedisLagTest(unittest.TestCase):
    def setUp(self):
        self.lag = load_module()
        self.client = Mock(spec=["list_topics", "committed", "get_watermark_offsets"])
        self.meta = SimpleNamespace(error=None, partitions={
            0: SimpleNamespace(error=None), 1: SimpleNamespace(error=None),
        })
        self.client.list_topics.return_value = SimpleNamespace(topics={"events": self.meta})
        self.client.committed.return_value = [
            TopicPartition("events", 1, 12), TopicPartition("events", 0, 5),
        ]
        self.client.get_watermark_offsets.side_effect = [(2, 12), (12, 12)]

    def request(self, path="/metrics"):
        handler = SimpleNamespace(
            path=path, server=SimpleNamespace(client=self.client, topic="events", group="redis"),
            send_response=Mock(), send_header=Mock(), send_error=Mock(), end_headers=Mock(),
            wfile=io.BytesIO(),
        )
        with patch("builtins.print"):
            self.lag.Handler.do_GET(handler)
        if path == "/metrics":
            handler.send_response.assert_called_once_with(200)
            handler.send_header.assert_any_call("Content-Length", str(len(handler.wfile.getvalue())))
        else:
            handler.send_error.assert_called_once_with(404)
        return handler.wfile.getvalue().decode()

    def assertUnavailable(self):
        body = self.request()
        self.assertIn('team5_redis_consumer_lag_available{group_id="redis",topic="events"} 0\n', body)
        self.assertNotIn("team5_redis_consumer_lag{", body)

    def test_reports_lag_per_partition_including_zero(self):
        body = self.request()
        self.assertIn('team5_redis_consumer_lag_available{group_id="redis",topic="events"} 1\n', body)
        self.assertIn('team5_redis_consumer_lag{group_id="redis",topic="events",partition="0"} 7\n', body)
        self.assertIn('team5_redis_consumer_lag{group_id="redis",topic="events",partition="1"} 0\n', body)

    def test_partial_duplicate_foreign_or_missing_offsets(self):
        p0 = TopicPartition("events", 0, 0)
        for offsets in (None, [], [p0], [p0, p0], [p0, TopicPartition("other", 1, 1)],
                        [p0, TopicPartition("events", 2, 1)],
                        [p0, TopicPartition("events", 1, OFFSET_INVALID)]):
            with self.subTest(offsets=offsets):
                self.client.committed.return_value = offsets
                self.assertUnavailable()
                self.client.get_watermark_offsets.assert_not_called()

    def test_out_of_range_or_invalid_watermarks_invalidate_all_partitions(self):
        for second in ((13, 18), (3, 11), (OFFSET_INVALID, 12)):
            with self.subTest(bounds=second):
                self.client.get_watermark_offsets.side_effect = [(2, 12), second]
                self.assertUnavailable()

    def test_partition_failure_after_partial_success_does_not_expose_partial_lag(self):
        self.client.get_watermark_offsets.side_effect = [(2, 12), KafkaException("offline")]
        self.assertUnavailable()

    def test_missing_topic_empty_metadata_or_partition_error(self):
        self.meta.partitions[1].error = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART)
        self.assertUnavailable()
        self.meta.partitions.clear()
        self.assertUnavailable()
        self.client.list_topics.return_value.topics.clear()
        self.assertUnavailable()
        self.client.committed.assert_not_called()

    def test_shared_deadline_includes_last_watermark(self):
        with patch.object(self.lag.time, "monotonic", side_effect=[0, 1, 2, 3, 4, 9]):
            self.assertUnavailable()
        self.assertEqual(self.client.get_watermark_offsets.call_args.kwargs["timeout"], 4)

    def test_unknown_route_skips_kafka(self):
        self.assertEqual(self.request("/"), "")
        self.client.list_topics.assert_not_called()

    def test_main_keeps_existing_environment_port_and_read_only_consumer(self):
        values = {"REFINED_TOPIC": "events", "REDIS_LAG_GROUP": "redis", "KAFKA_BOOTSTRAP_SERVERS": "unused"}
        with patch.dict(os.environ, values), patch.object(self.lag, "HTTPServer") as server:
            self.lag.main()
        server.assert_called_once_with(("0.0.0.0", 9111), self.lag.Handler)
        config = self.lag.Consumer.call_args.args[0]
        self.assertEqual(config["group.id"], "redis")
        self.assertFalse(config["enable.auto.commit"])
        self.assertFalse(config["enable.auto.offset.store"])
        self.assertFalse(config["allow.auto.create.topics"])
        consumer = self.lag.Consumer.return_value
        consumer.subscribe.assert_not_called()
        consumer.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
