# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/aws_prometheus/tasks/main.yml](../../../../../../srcs/ansible/roles/aws_prometheus/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Require one explicit discovery source when monitoring is enabled`, `ansible.builtin.command/Read the live configuration and resource version without printing credentials`, `block/Reconcile only the owned job and preserve all other bytes`, `ansible.builtin.assert/Refuse conflicting jobs, ambiguous headers or malformed ownership markers`, `block/Validate and install only a changed configuration`, `ansible.builtin.command/Validate the candidate in the running Prometheus image before patching`, `ansible.builtin.command/Replace just prometheus.yml if the ConfigMap version still matches`, `block/Reload the validated configuration or restore the exact previous key`, `ansible.builtin.include_tasks/`, `ansible.builtin.command/Restore the previous key only if nobody else modified the ConfigMap`, `ansible.builtin.fail/` |
| 파라미터 | `aws_monitoring_enabled`, `aws_monitoring_sd_url`, `aws_monitoring_targets`, `aws_prom_kubectl`, `that`, `when`, `current_map`, `previous`, `marker`, `unmanaged`, `header`, `job_indent`, `snippet`, `desired`, `patch_cmd`, `fail_msg`, `cmd`, `stdin`, `stdin_add_newline`, `aws_prom_expected`, `msg` |
| 호출 | `aws-vm.yml.j2`, `kubectl`, `promtool`, `ansible.builtin.assert`, `ansible.builtin.command`, `block`, `ansible.builtin.include_tasks`, `reload.yml`, `ansible.builtin.fail` |
| 기능 | 기존 작업과 들여쓰기를 유지해 aws-vm 구간만 추가하거나 해제한다. 버전을 확인하고 재로딩 실패 시 이전 값으로 복구한다. |
