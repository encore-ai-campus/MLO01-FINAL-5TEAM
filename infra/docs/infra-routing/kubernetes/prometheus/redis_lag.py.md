# kubernetes/prometheus/redis_lag.py

| 항목 | 내용 |
|---|---|
| 경로 | [redis_lag.py](../../../../srcs/kubernetes/prometheus/redis_lag.py) |
| 시그니처 | `def scrape(client, topic)` · `def scrape.remaining()` · `def metrics(client, topic, group)` · `class Handler(BaseHTTPRequestHandler)` · `def Handler.do_GET(self)` · `def Handler.log_message(self, _format, *_args)` · `def main()` |
| 파라미터 | `client` · `topic` · `group` · `self` · `_format` · `_args` |
| 호출 | `main` · `KafkaException` · `TopicPartition` · `ValueError` · `client.committed` · `client.get_watermark_offsets` · `client.list_topics` · `metadata.partitions.keys` · `metadata.partitions.values` · `positions.keys` · `remaining` · `rows.append` · `sorted` · `time.monotonic` · `TimeoutError` · `json.dumps` · `lines.extend` · `print` · `scrape` · `type` · `len` · `metrics` · `self.end_headers` · `self.send_error` · `self.send_header` · `self.send_response` · `self.wfile.write` · `str` · `Consumer` · `HTTPServer` · `client.close` · `server.serve_forever` |
| 기능 | Expose Kafka lag for the Data06 Redis consumer group without joining it. |
