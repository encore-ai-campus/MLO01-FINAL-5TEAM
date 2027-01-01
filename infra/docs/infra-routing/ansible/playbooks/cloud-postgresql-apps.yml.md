# cloud-postgresql-apps.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-postgresql-apps.yml](../../../../srcs/ansible/playbooks/cloud-postgresql-apps.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Prepare application databases on the private cloud Patroni cluster` |
| 파라미터 | `cloud_db_passwords`, `postgresql`, `become` |
| 호출 | `cloud_postgresql_apps`, `ansible.builtin.import_playbook`, `cloud-inventory.yml`, `play` |
| 기능 | 클라우드 인벤토리를 확인하고 PostgreSQL 3대에 앱 DB 준비 역할을 실행한다. |
