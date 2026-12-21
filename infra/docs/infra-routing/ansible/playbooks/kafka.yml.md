# Kafka 클러스터 배포

| 항목 | 내용 |
|---|---|
| 경로 | [kafka.yml](../../../../srcs/ansible/playbooks/kafka.yml) |
| 시그니처 | 플레이북 `kafka.yml`, 대상 `kafka` |
| 파라미터 | `kafka_cluster_id`, 호스트별 `kafka_node_id`와 `ansible_host` |
| 호출 | 역할 `kafka`의 설치 작업과 `tasks/refresh.yml` |
| 기능 | 세 VM에 Kafka 브로커·컨트롤러를 배치한다. 기존 서비스의 설정 변경은 한 대씩 적용한다. |
