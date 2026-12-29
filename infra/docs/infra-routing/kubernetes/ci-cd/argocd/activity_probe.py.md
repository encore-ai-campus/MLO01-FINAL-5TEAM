# 서비스 작업 상태 읽기

| 항목 | 내용 |
|---|---|
| 경로 | [activity_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/activity_probe.py) |
| 시그니처 | `def request(port, path, payload=...)` · `def conversion(text)` · `def conversion.gauge(name)` · `def clock(client)` · `def tracking_idle()` · `def dags_idle()` · `def caught_up(client, topics, partitions)` · `def spark_offsets(uri, batch)` · `def spark_offsets.read(*args)` · `def stream(app, state)` · `def main(name)` |
| 파라미터 | `port` · `path` · `payload` · `text` · `name` · `client` · `topics` · `partitions` · `uri` · `batch` · `args` · `app` · `state` |
| 호출 | `json.dumps` · `main` · `print` · `sys.exit` · `type` · `HTTPConnection` · `ValueError` · `conn.close` · `conn.getresponse` · `conn.request` · `response.read` · `all` · `any` · `available.keys` · `available.values` · `buffered.keys` · `buffered.values` · `dict` · `gauge` · `lag.keys` · `lag.values` · `running.keys` · `int` · `len` · `re.findall` · `after.get` · `before.get` · `client.hgetall` · `client.hvals` · `isinstance` · `json.loads` · `page.get` · `request` · `result.get` · `set` · `connection.exec_driver_sql` · `create_engine` · `engine.connect` · `TopicPartition` · `client.get_watermark_offsets` · `client.list_topics` · `map` · `str` · `max` · `re.fullmatch` · `read` · `uri.split` · `subprocess.run` · `Consumer` · `caught_up` · `client.close` · `spark_offsets` · `topics.append` · `Path` · `client.ping` · `clock` · `conversion` · `dags_idle` · `django.setup` · `os.environ.setdefault` · `redis_client` · `stream` · `tracking_idle` |
| 기능 | 피드백 마감 오프셋 조회에만 JVM 힙 256 MiB, 호출당 85초를 적용한다. MLflow 실험 목록과 실행·예약 응답의 구조를 검사하고 페이지가 누락되면 유휴로 판단하지 않는다. 재생 시계와 작업 상태를 읽는다. 장바구니·구매 전환 워커에서는 상태와 작업 마무리 지원 여부를 확인한다. |
