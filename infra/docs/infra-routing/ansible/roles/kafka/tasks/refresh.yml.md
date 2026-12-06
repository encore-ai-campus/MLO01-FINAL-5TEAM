# Kafka 순차 재시작

| 항목 | 내용 |
|---|---|
| 경로 | [refresh.yml](../../../../../../srcs/ansible/roles/kafka/tasks/refresh.yml) |
| 시그니처 | 역할 `kafka`의 `tasks/refresh.yml` |
| 파라미터 | 현재 실행 프로세스의 `/run/kafka/config.sha256` |
| 호출 | `health.yml`, `sha256sum`, systemd의 `kafka` 서비스 |
| 기능 | 브로커 상태를 확인한 뒤 설정이 바뀐 브로커를 다시 시작하고 재합류를 확인한다. |
