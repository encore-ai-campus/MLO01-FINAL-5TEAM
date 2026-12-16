# Kafka 설치 태스크

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/kafka/tasks/main.yml) |
| 시그니처 | 역할 `kafka`의 `tasks/main.yml` |
| 파라미터 | 3대의 `kafka_node_id`, 공통 `kafka_cluster_id`, `ansible_host`, Kafka 배포판·저장 경로 |
| 호출 | APT, `get_url`, `unarchive`, `server.properties.j2`, `format-storage.sh`, `kafka.service.j2`, systemd |
| 기능 | Java와 Kafka 설치 후 각 노드의 저장소 식별자를 검사하고 서비스를 기동한다. |
