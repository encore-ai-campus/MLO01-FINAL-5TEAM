# cloud-postgresql-restore.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-postgresql-restore.yml](../../../../srcs/ansible/playbooks/cloud-postgresql-restore.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Run an explicitly requested recovery drill on a single native cloud replica`, `ansible.builtin.assert/Require a named non-Redis member and an optional zoned point in time`, `ansible.builtin.import_role/` |
| 파라미터 | `cloud_restore_host`, `cloud_restore_time`, `postgresql`, `postgresql_backup_enabled`, `become`, `that`, `fail_msg`, `tags`, `name`, `tasks_from` |
| 호출 | `cloud-inventory.yml`, `cloud-health.yml`, `cloud_postgresql_restore`, `ansible.builtin.import_playbook`, `play`, `ansible.builtin.assert`, `ansible.builtin.import_role` |
| 기능 | 백업 상태를 확인하고 직접 선택한 비Redis 복제본 한 대에서만 복원 검증을 실행한다. |
