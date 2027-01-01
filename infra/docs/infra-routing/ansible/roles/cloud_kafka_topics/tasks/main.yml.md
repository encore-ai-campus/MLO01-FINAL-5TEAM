# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_kafka_topics/tasks/main.yml](../../../../../../srcs/ansible/roles/cloud_kafka_topics/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Require the full cloud inventory and a distinct KRaft cluster`, `ansible.builtin.command/Check the cluster and reconcile only missing business topics`, `ansible.builtin.debug/Show the selected topics and any missing or newly created names` |
| 파라미터 | `onprem`, `brokers`, `cloud_kafka_replay_run_id`, `that`, `fail_msg`, `tags`, `argv`, `expand_argument_vars`, `msg` |
| 호출 | `topics.py`, `ansible.builtin.assert`, `ansible.builtin.command`, `ansible.builtin.debug` |
| 기능 | VM 및 부분 인벤토리를 거부하고 한 브로커에서 점검 또는 생성을 실행한다. |
