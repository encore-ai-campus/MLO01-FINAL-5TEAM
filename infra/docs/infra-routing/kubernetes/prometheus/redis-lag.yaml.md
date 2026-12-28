# kubernetes/prometheus/redis-lag.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [redis-lag.yaml](../../../../srcs/kubernetes/prometheus/redis-lag.yaml) |
| 시그니처 | `Deployment/obs273-redis-lag` · `Service/obs273-redis-lag` |
| 파라미터 | KAFKA_BOOTSTRAP_SERVERS, RUN_ID, REFINED_TOPIC, REDIS_LAG_GROUP |
| 호출 | nov-full-20261212-run, obs273-redis-lag, /exporter/redis-lag.py |
| 기능 | 기본 소비 그룹의 밀림과 측정 가능 여부를 9111 포트에 노출한다. |
