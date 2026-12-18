# 서비스 작업 상태 읽기

| 항목 | 내용 |
|---|---|
| 경로 | [activity_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/activity_probe.py) |
| 시그니처 | `def request(port, path, payload=...)` · `def conversion(text)` · `def conversion.gauge(name)` · `def clock(client)` · `def tracking_idle()` · `def dags_idle()` · `def caught_up(client, topics, partitions)` · `def spark_offsets(uri, batch)` · `def spark_offsets.read(*args)` · `def stream(app, state)` · `def main(name)` |
| 파라미터 | `port` · `path` · `payload` · `text` · `name` · `client` · `topics` · `partitions` · `uri` · `batch` · `args` · `app` · `state` |
| 호출 | `json.dumps` · `main` · `print` · `sys.exit` · `type` · `HTTPConnection` · `ValueError` · `conn.close` · `conn.getresponse` · `conn.request` · `response.read` · `all` · `any` · `available.keys` · `available.values` · `buffered.keys` · `buffered.values` · `dict` · `gauge` · `lag.keys` · `lag.values` · `running.keys` · `int` · `len` · `re.findall` · `after.get` · `before.get` · `client.hgetall` · `client.hvals` · `isinstance` · `json.loads` · `page.get` · `request` · `result.get` · `set` · `connection.exec_driver_sql` · `create_engine` · `engine.connect` · `TopicPartition` · `client.get_watermark_offsets` · `client.list_topics` · `map` · `str` · `max` · `re.fullmatch` · `read` · `uri.split` · `subprocess.run` · `Consumer` · `caught_up` · `client.close` · `spark_offsets` · `topics.append` · `CartAction.objects.filter` · `client.ping` · `clock` · `conversion` · `dags_idle` · `django.setup` · `os.environ.setdefault` · `redis_client` · `stream` · `tracking_idle` |
| 기능 | 기존 컨테이너에서 재생 시계, 일 마감 차단, 워커 대기 건수, Spark 배치와 Kafka 처리 위치, Airflow 및 MLflow 실행 상태를 읽는다. 체크포인트와 소비 위치를 변경하지 않는다. |
