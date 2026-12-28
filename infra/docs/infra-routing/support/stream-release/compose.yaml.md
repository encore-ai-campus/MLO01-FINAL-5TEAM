# 스트리밍 교체 검증 환경

| 항목 | 내용 |
|---|---|
| 경로 | [compose.yaml](../../../../srcs/support/stream-release/compose.yaml) |
| 시그니처 | `service/kafka` · `service/redis` · `service/smoke` |
| 파라미터 | `KAFKA_NODE_ID` · `KAFKA_PROCESS_ROLES` · `KAFKA_CONTROLLER_QUORUM_VOTERS` · `KAFKA_CONTROLLER_LISTENER_NAMES` · `KAFKA_INTER_BROKER_LISTENER_NAME` · `KAFKA_LISTENERS` · `KAFKA_ADVERTISED_LISTENERS` · `KAFKA_LISTENER_SECURITY_PROTOCOL_MAP` · `KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR` · `KAFKA_OFFSETS_TOPIC_NUM_PARTITIONS` · `KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR` · `KAFKA_TRANSACTION_STATE_LOG_MIN_ISR` · `KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS` · `KAFKA_AUTO_CREATE_TOPICS_ENABLE` · `KAFKA_HEAP_OPTS` · `PYTHONPATH` · `SPARK_LOCAL_IP` · `DATA06_CHECKPOINT_ROOT` · `DATA06_USER_STATE_STORAGE_FORMAT` · `DATA06_INTEREST_STORAGE_FORMAT` · `PYTHONDONTWRITEBYTECODE` · `STREAM_SMOKE_IMAGE` · 내부 네트워크와 상태 볼륨 |
| 호출 | `apache/kafka:4.4.0` · `redis:8.2-alpine` · `${STREAM_SMOKE_IMAGE:?Specify a local Spark stream runtime image}` |
| 기능 | 내부 네트워크에서 Kafka와 Redis를 시작하고, 소스는 읽기 전용으로 연결한 Spark 컨테이너가 테스트 볼륨에 기록한다. |
