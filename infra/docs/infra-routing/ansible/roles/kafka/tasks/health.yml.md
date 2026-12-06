# Kafka 브로커 상태 확인

| 항목 | 내용 |
|---|---|
| 경로 | [health.yml](../../../../../../srcs/ansible/roles/kafka/tasks/health.yml) |
| 시그니처 | 역할 `kafka`의 `tasks/health.yml` |
| 파라미터 | `kafka_home`, `ansible_host` |
| 호출 | `kafka-broker-api-versions.sh`, `kafka-topics.sh --describe --under-replicated-partitions` |
| 기능 | 클러스터의 1·2·3번 브로커가 모두 응답하고 동기 복제본이 부족한 파티션이 없는지 확인한다. |
