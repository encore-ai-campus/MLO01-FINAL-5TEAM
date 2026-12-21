# Kafka 메시지 왕복 검증

| 항목 | 내용 |
|---|---|
| 경로 | [verify-messaging.sh](../../../../../../srcs/ansible/roles/kafka/files/verify-messaging.sh) |
| 시그니처 | `verify-messaging.sh KAFKA_HOME BOOTSTRAP` |
| 파라미터 | `$1` Kafka 설치 경로, `$2` 브로커 주소 |
| 호출 | `verify-messaging.sh::topic_command`, `kafka-topics.sh`, `kafka-console-producer.sh`, `kafka-console-consumer.sh` |
| 기능 | 파티션 3개에 각각 동기 복제본 3개가 준비되면 고유한 메시지를 보내서 읽고 임시 토픽을 삭제한다. |
