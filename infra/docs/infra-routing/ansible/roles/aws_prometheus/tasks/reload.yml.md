# reload.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/aws_prometheus/tasks/reload.yml](../../../../../../srcs/ansible/roles/aws_prometheus/tasks/reload.yml) |
| 시그니처 | `ansible.builtin.command/Wait for the exact ConfigMap key to be projected into the running pod`, `ansible.builtin.command/Validate the mounted configuration including rule files`, `ansible.builtin.command/Record the last successful config timestamp`, `ansible.builtin.command/Signal only a Prometheus PID 1 without restarting the pod`, `ansible.builtin.command/Require a successful reload with a new timestamp` |
| 파라미터 | `aws_prom_exec`, `aws_prom_kubectl`, `aws_prom_api`, `aws_prom_expected`, `cmd`, `strip_empty_ends`, `argv` |
| 호출 | `kubectl`, `promtool`, `ansible.builtin.command` |
| 기능 | 마운트된 파일과 규칙을 검사하고 Prometheus 프로세스에 HUP 신호를 보낸 후 재로딩 성공과 시각을 확인한다. |
