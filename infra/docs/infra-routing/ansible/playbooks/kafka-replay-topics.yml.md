# ansible/playbooks/kafka-replay-topics.yml

| 항목 | 내용 |
|---|---|
| 경로 | [kafka-replay-topics.yml](../../../../srcs/ansible/playbooks/kafka-replay-topics.yml) |
| 시그니처 | `play/Kafka 재생 시험 토픽 준비` · `block/브로커 한 대에서 두 재생 토픽 준비 및 검증` · `ansible.builtin.assert/재생 실행 ID와 전용 토픽 이름 확인` · `ansible.builtin.command/기존 Kafka 토픽 조회` · `ansible.builtin.command/빠진 원본 및 정제 토픽 생성` · `ansible.builtin.command/파티션 수와 복제 계수 조회` · `ansible.builtin.assert/두 토픽의 파티션과 복제 계수가 각각 3인지 확인` · `ansible.builtin.command/기존 토픽의 ISR 및 타임스탬프 설정 보정` · `ansible.builtin.command/실제 Kafka 토픽 설정과 파티션별 ISR 검증` · `ansible.builtin.debug/검증 결과 출력` |
| 파라미터 | `kafka` · `replay_run_manifest` · `replay_run` · `replay_topics` · `kafka_topic_cli` · `kafka_topic_shape_pattern` · `kafka_min_isr_pattern` · `kafka_timestamp_pattern` · `kafka_full_isr_pattern` · `that` · `argv` · `loop` · `fail_msg` · `when` · `var` |
| 호출 | `play` · `block` · `ansible.builtin.assert` · `ansible.builtin.command` · `ansible.builtin.debug` |
| 기능 | play/Kafka 재생 시험 토픽 준비 · block/브로커 한 대에서 두 재생 토픽 준비 및 검증 · ansible.builtin.assert/재생 실행 ID와 전용 토픽 이름 확인 등 playbooks 구성을 관리한다. |
