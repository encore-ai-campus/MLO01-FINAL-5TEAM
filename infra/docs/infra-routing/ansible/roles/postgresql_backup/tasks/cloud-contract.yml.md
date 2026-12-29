# cloud-contract.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/tasks/cloud-contract.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/cloud-contract.yml) |
| 시그니처 | `ansible.builtin.assert/Require the validated native cloud and EC2 instance role only` |
| 파라미터 | `cloud_pg_validated`, `postgresql_backup_enabled`, `backup_retention_full`, `that`, `fail_msg` |
| 호출 | `assert`, `ansible.builtin.assert` |
| 기능 | 클라우드 3대와 전체 2세트 보관을 확인하고 VM용 고정 키나 저장소 설정을 거부한다. |
