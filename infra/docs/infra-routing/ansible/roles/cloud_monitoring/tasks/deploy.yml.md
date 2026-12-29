# deploy.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/tasks/deploy.yml](../../../../../../srcs/ansible/roles/cloud_monitoring/tasks/deploy.yml) |
| 시그니처 | `ansible.builtin.command/Install cloud storage and dashboards without forcing field ownership` |
| 파라미터 | `cloud_kube`, `cloud_stack`, `cloud_diff`, `argv`, `stdin`, `when` |
| 호출 | `kubectl`, `ansible.builtin.command` |
| 기능 | 사전 비교에서 확인한 변경만 서버 측 적용으로 반영한다. |
