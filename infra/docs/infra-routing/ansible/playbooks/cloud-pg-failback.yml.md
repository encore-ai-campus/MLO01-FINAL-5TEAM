# cloud-pg-failback.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-pg-failback.yml](../../../../srcs/ansible/playbooks/cloud-pg-failback.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Manage preferred primary only on native cloud PostgreSQL hosts` |
| 파라미터 | `cloud_pg_failback`, `postgresql`, `become` |
| 호출 | `cloud-inventory.yml`, `cloud_pg_failback`, `ansible.builtin.import_playbook`, `play` |
| 기능 | 클라우드 인벤토리 검증 후 PostgreSQL 노드에만 자동 복귀 타이머 역할을 적용한다. |
