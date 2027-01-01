# cloud-postgresql-verify.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-postgresql-verify.yml](../../../../srcs/ansible/playbooks/cloud-postgresql-verify.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Check backup configuration, archiving and repository integrity on demand`, `ansible.builtin.import_role/`, `ansible.builtin.command/Verify archived WAL and backup objects once from the current primary` |
| 파라미터 | `pg_cloud_command`, `pg_cloud_patroni`, `postgresql`, `postgresql_backup_enabled`, `become`, `name`, `tasks_from`, `argv`, `when` |
| 호출 | `cloud-inventory.yml`, `cloud-health.yml`, `pgbackrest`, `ansible.builtin.import_playbook`, `play`, `ansible.builtin.import_role`, `ansible.builtin.command` |
| 기능 | 세 노드의 상태를 대조하고 현재 Primary에서 저장소 무결성을 확인한다. |
