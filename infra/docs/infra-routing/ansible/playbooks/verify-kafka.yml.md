# Kafka 발행·소비 검증

| 항목 | 내용 |
|---|---|
| 경로 | [verify-kafka.yml](../../../../srcs/ansible/playbooks/verify-kafka.yml) |
| 시그니처 | 플레이북 `verify-kafka.yml`, 대상 `kafka` |
| 파라미터 | 인벤토리의 브로커 주소, 역할 기본값 `kafka_home` |
| 호출 | 역할 `kafka`의 `tasks/smoke.yml` |
| 기능 | 한 브로커에서 클러스터의 임시 토픽을 통해 메시지 왕복을 확인한다. |
