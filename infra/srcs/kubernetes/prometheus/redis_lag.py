"""Expose Kafka lag for the Data06 Redis consumer group without joining it."""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from confluent_kafka import Consumer, KafkaException, OFFSET_INVALID, TopicPartition


def scrape(client, topic):
    """Return a complete snapshot. Never report partial lag or guess missing offsets."""
    deadline = time.monotonic() + 8

    def remaining():
        delay = deadline - time.monotonic()
        if delay <= 0:
            raise TimeoutError("Kafka offset lookup exceeded its deadline")
        return delay

    metadata = client.list_topics(topic, timeout=remaining()).topics[topic]
    if metadata.error:
        raise KafkaException(metadata.error)
    if not metadata.partitions:
        raise ValueError("No partitions")
    for partition in metadata.partitions.values():
        if partition.error:
            raise KafkaException(partition.error)

    partitions = [TopicPartition(topic, number) for number in sorted(metadata.partitions)]
    offsets = client.committed(partitions, timeout=remaining())
    if not offsets:
        raise ValueError("No committed offsets")
    positions = {}
    for pos in offsets:
        if pos.error:
            raise KafkaException(pos.error)
        if pos.topic != topic or pos.partition in positions or pos.offset == OFFSET_INVALID:
            raise ValueError("Missing or ambiguous committed offset")
        positions[pos.partition] = pos
    if positions.keys() != metadata.partitions.keys():
        raise ValueError("Committed offsets do not cover the expected partitions")

    rows = []
    for number in sorted(positions):
        pos = positions[number]
        low, high = client.get_watermark_offsets(pos, timeout=remaining())
        if not 0 <= low <= pos.offset <= high:
            raise ValueError("Committed offset outside retained Kafka range")
        rows.append((number, high - pos.offset))
    remaining()
    return rows


def metrics(client, topic, group):
    labels = f"group_id={json.dumps(group)},topic={json.dumps(topic)}"
    try:
        rows = scrape(client, topic)
        status = 1
    except (KafkaException, KeyError, TimeoutError, ValueError) as exc:
        print(f"Kafka lag unavailable: {type(exc).__name__}", flush=True)
        rows, status = [], 0
    lines = [
        "# HELP team5_redis_consumer_lag_available Whether every partition was measured.",
        "# TYPE team5_redis_consumer_lag_available gauge",
        f"team5_redis_consumer_lag_available{{{labels}}} {status}",
        "# HELP team5_redis_consumer_lag Kafka end offset minus committed offset.",
        "# TYPE team5_redis_consumer_lag gauge",
    ]
    lines.extend(f'team5_redis_consumer_lag{{{labels},partition="{part}"}} {lag}' for part, lag in rows)
    return ("\n".join(lines) + "\n").encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        body = metrics(self.server.client, self.server.topic, self.server.group)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


def main():
    topic = os.environ["REFINED_TOPIC"]
    group = os.environ["REDIS_LAG_GROUP"]
    client = Consumer({
        "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
        "group.id": group,
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "allow.auto.create.topics": False,
        "isolation.level": "read_committed",
        "socket.timeout.ms": 4000,
        "log_level": 0,
    })
    try:
        with HTTPServer(("0.0.0.0", 9111), Handler) as server:
            server.client = client
            server.topic = topic
            server.group = group
            server.serve_forever()
    finally:
        client.close()


if __name__ == "__main__":
    main()
