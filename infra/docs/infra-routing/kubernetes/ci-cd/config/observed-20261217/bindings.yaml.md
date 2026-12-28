# kubernetes/ci-cd/config/observed-20261217/bindings.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [bindings.yaml](../../../../../../srcs/kubernetes/ci-cd/config/observed-20261217/bindings.yaml) |
| 시그니처 | `Deployment/frontend` · `Deployment/conversion-request-worker` · `Deployment/redis-consumer` · `Deployment/spark-decision` · `Deployment/delta-loader` |
| 파라미터 | `apps/v1` · `django` · `default` · `worker` · `replicas=3` · `redis-consumer` · `RUN_ID` · `ACTION_TOPIC` · `REFINED_TOPIC` · `DATA06_REPLAY_SPEED` · `DATA06_DECISION_ID_RETENTION_SECONDS` · `DATA06_STARTING_OFFSETS_JSON` · `provide-prometheus-client` · `port=9110` · `driver` · `limits.memory=4Gi` · `requests.cpu=1500m` · `requests.memory=4Gi` · `DATA06_DELTA_BOUNDED_HISTORY_COLLECT` · `DATA06_DELTA_BROADCAST_SESSION_KEYS` · `DATA06_DELTA_CACHE_RELEASE_BATCHES` · `DATA06_DELTA_EVENT_ID_PRUNING` · `DATA06_DELTA_HISTORY_MAX_ROWS` · `DATA06_DELTA_RECENT_HISTORY_FILTER` · `DATA06_DELTA_SCHEDULER_METRICS` · `DATA06_DELTA_STATIC_HISTORY_FILTER` · `limits.memory=5Gi` · `requests.memory=5Gi` |
| 호출 | `screen-live-clock-0756393dad8d` · `conversion-worker-code-a202b7cb4f83` · `seonghyeonjo2/final-project:api-sha-ab54bdf@sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2` · `nov-full-redis-writes-e8a80e59a2` · `nov-full-20261212-run` · `nov-full-key-order-3643d7a24b51` · `nov-full-delta-event-prune-4baecc647ec9` |
| 기능 | `Deployment/frontend` · `Deployment/conversion-request-worker` · `Deployment/redis-consumer` · `Deployment/spark-decision`의 클러스터 리소스 구성을 정의한다. |
