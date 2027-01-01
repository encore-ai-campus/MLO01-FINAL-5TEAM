# cloud.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud.yml](../../../../srcs/ansible/playbooks/cloud.yml) |
| 시그니처 | `ansible.builtin.import_playbook/` |
| 파라미터 | 없음 |
| 호출 | `cloud-inventory.yml`, `onprem.yml`, `cloud-pg-failback.yml`, `ansible.builtin.import_playbook` |
| 기능 | 기존 기반 구축 후 클라우드에만 PostgreSQL 자동 복귀 정책을 적용한다. |
