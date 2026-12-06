# Kafka systemd 서비스

| 항목 | 내용 |
|---|---|
| 경로 | [kafka.service.j2](../../../../../../srcs/ansible/roles/kafka/templates/kafka.service.j2) |
| 시그니처 | `kafka.service` Jinja2 템플릿 |
| 파라미터 | `kafka_home`, `ansible_facts.architecture` |
| 호출 | `kafka-server-start.sh /etc/kafka/server.properties` |
| 기능 | Kafka 서비스 계정, JVM 힙, 설정 경로, 로그와 재시작 정책을 지정한다. |
