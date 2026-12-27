# ansible/playbooks/kafka-clean-retention.yml

| 항목 | 내용 |
|---|---|
| 경로 | [kafka-clean-retention.yml](../../../../srcs/ansible/playbooks/kafka-clean-retention.yml) |
| 시그니처 | `play/Redis 소비용 정제 토픽 30일 보존` · `block/한 브로커에서 토픽 설정 관리` · `ansible.builtin.command/현재 메시지 보존 기간 조회` · `ansible.builtin.command/정제 토픽에만 30일 보존 적용` · `ansible.builtin.command/변경 후 보존 기간 확인` |
| 파라미터 | `kafka` · `retention_ms` · `retention_pattern` · `kafka_config_cli` · `current_values` · `needs_change` · `argv` · `when` |
| 호출 | `play` · `block` · `ansible.builtin.command` · Kafka의 `kafka-configs.sh` |
| 기능 | 기존 `rec_behavior_clean` 토픽의 `retention.ms`를 읽고 30일과 다를 때만 변경한 뒤 재조회한다. [운영 절차](../../../ansible/onprem.md#정제-토픽-보존-기간)를 따른다. |
