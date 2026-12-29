# cloud-kafka-topics.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-kafka-topics.yml](../../../../srcs/ansible/playbooks/cloud-kafka-topics.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Prepare native cloud business topics once per Kafka cluster` |
| 파라미터 | `kafka` |
| 호출 | `cloud-inventory.yml`, `cloud_kafka_topics`, `ansible.builtin.import_playbook`, `play` |
| 기능 | 클라우드 인벤토리 검사 후 기존 Kafka 클러스터에서 업무용 토픽을 준비한다. |
