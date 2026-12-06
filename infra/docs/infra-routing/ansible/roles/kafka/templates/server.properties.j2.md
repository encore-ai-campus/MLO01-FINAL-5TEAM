# Kafka 브로커 설정

| 항목 | 내용 |
|---|---|
| 경로 | [server.properties.j2](../../../../../../srcs/ansible/roles/kafka/templates/server.properties.j2) |
| 시그니처 | `server.properties` Jinja2 템플릿 |
| 파라미터 | `kafka_node_id`, `groups['kafka']`, `hostvars`, `ansible_host`, `kafka_data_dir` |
| 호출 | 역할 `kafka`가 호스트마다 렌더링 |
| 기능 | KRaft 멤버, 브로커·컨트롤러 리스너, 기본 복제 계수와 최소 동기 복제본 수를 지정한다. |
