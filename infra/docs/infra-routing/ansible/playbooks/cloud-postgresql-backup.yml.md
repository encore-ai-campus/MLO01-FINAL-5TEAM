# cloud-postgresql-backup.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-postgresql-backup.yml](../../../../srcs/ansible/playbooks/cloud-postgresql-backup.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Check the native cloud backup contract before any SSH connection`, `ansible.builtin.import_role/` |
| 파라미터 | `postgresql_backup_enabled`, `postgresql`, `name`, `tasks_from`, `tags` |
| 호출 | `cloud-inventory.yml`, `cloud-contract.yml`, `postgresql/onprem.yml`, `ansible.builtin.import_playbook`, `play`, `ansible.builtin.import_role` |
| 기능 | 클라우드 설정만 허용한 뒤 기존 DB 구축 절차에서 WAL 보관과 예약 백업을 활성화한다. |
