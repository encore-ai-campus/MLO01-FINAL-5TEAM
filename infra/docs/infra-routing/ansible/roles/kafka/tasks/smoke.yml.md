# Kafka 메시지 검증 태스크

| 항목 | 내용 |
|---|---|
| 경로 | [smoke.yml](../../../../../../srcs/ansible/roles/kafka/tasks/smoke.yml) |
| 시그니처 | 역할 `kafka`의 `tasks/smoke.yml` |
| 파라미터 | `kafka_home`, `ansible_host` |
| 호출 | `verify-messaging.sh` |
| 기능 | 선택한 브로커에서 임시 토픽으로 발행과 소비를 검증한다. |
