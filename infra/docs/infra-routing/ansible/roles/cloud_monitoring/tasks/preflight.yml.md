# preflight.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/tasks/preflight.yml](../../../../../../srcs/ansible/roles/cloud_monitoring/tasks/preflight.yml) |
| 시그니처 | `ansible.builtin.command/Require the existing Grafana admin password without logging it`, `ansible.builtin.command/Require the EBS driver on every eligible worker`, `ansible.builtin.command/Read only the resources named by the cloud manifest`, `ansible.builtin.assert/Refuse to take over existing monitoring resources`, `ansible.builtin.command/Preview the server-side changes before installing exporters` |
| 파라미터 | `cloud_kube`, `cloud_stack`, `groups.workers`, `cloud_current`, `cloud_diff`, `argv`, `loop`, `stdin`, `current`, `existing`, `that`, `fail_msg`, `when` |
| 호출 | `kubectl`, `ansible.builtin.command`, `ansible.builtin.assert` |
| 기능 | Grafana 관리자 Secret, 워커의 EBS CSI 드라이버와 기존 리소스 소유권을 확인하고 서버 측 적용 차이를 조회한다. |
