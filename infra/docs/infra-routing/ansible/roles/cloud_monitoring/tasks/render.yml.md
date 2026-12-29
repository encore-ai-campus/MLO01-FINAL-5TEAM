# render.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/tasks/render.yml](../../../../../../srcs/ansible/roles/cloud_monitoring/tasks/render.yml) |
| 시그니처 | `ansible.builtin.assert/Require the full native inventory and the reviewed Terraform storage output`, `ansible.builtin.assert/Match each host to the Terraform inventory before opening SSH`, `ansible.builtin.set_fact/Build the AWS dashboard labels from the unique cloud hosts`, `ansible.builtin.command/Render only the cloud resources locally using the shared AWS scrape job`, `ansible.builtin.set_fact/Retain the validated manifest for the same control plane` |
| 파라미터 | `cloud_prometheus_storage_file`, `groups`, `hostvars`, `aws_monitoring_sd_url`, `aws_node_exporter_enabled`, `ansible_playbook_python`, `that`, `fail_msg`, `loop`, `target`, `cloud_targets`, `aws_monitoring_targets`, `argv`, `stdin`, `expand_argument_vars`, `cloud_stack` |
| 호출 | `aws-vm.yml.j2`, `render.py`, `ansible.builtin.assert`, `ansible.builtin.set_fact`, `ansible.builtin.command` |
| 기능 | 전체 인벤토리 계약을 검사하고 고유 서버와 역할별 라벨을 생성해 관리 PC에서 매니페스트를 준비한다. |
