# verify.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/aws_prometheus/tasks/verify.yml](../../../../../../srcs/ansible/roles/aws_prometheus/tasks/verify.yml) |
| 시그니처 | `ansible.builtin.command/Wait for a healthy training host and its CPU, memory and root disk samples` |
| 파라미터 | `aws_prom_kubectl`, `aws_prom_api`, `selector`, `aws_training_query`, `argv` |
| 호출 | `kubectl`, `ansible.builtin.command` |
| 기능 | 기존 Prometheus에서 training 대상 한 대의 연결과 CPU·메모리·루트 디스크 지표가 함께 확인될 때까지 대기한다. |
