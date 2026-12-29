# cloud-health.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/tasks/cloud-health.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/cloud-health.yml) |
| 시그니처 | `ansible.builtin.import_tasks/`, `ansible.builtin.stat/Require an exact match to the managed AWS configuration`, `ansible.builtin.assert/Reject links, local repositories and unexpected AWS credentials`, `ansible.builtin.uri/Match the local cluster to the inventory`, `ansible.builtin.assert/Require the three managed PostgreSQL members and one primary`, `ansible.builtin.command/Check the scheduled service on each possible primary`, `ansible.builtin.command/Check WAL archiving on the current primary without forcing a WAL switch`, `ansible.builtin.set_fact/Use the same repository on every PostgreSQL member`, `ansible.builtin.command/Read S3 backup history without performing a backup`, `ansible.builtin.assert/Require a complete backup for the live database and no concurrent backup` |
| 파라미터 | `pg_cloud_config`, `pg_cloud_patroni`, `pg_cloud_info`, `tags`, `path`, `follow`, `postgresql_data_dir`, `postgresql_port`, `expected_config`, `that`, `url`, `use_proxy`, `nodes`, `argv`, `when`, `pg_cloud_command`, `stanza`, `db` |
| 호출 | `cloud-contract.yml`, `pgbackrest.conf.j2`, `systemctl`, `psql`, `pgbackrest`, `ansible.builtin.import_tasks`, `ansible.builtin.stat`, `ansible.builtin.assert`, `ansible.builtin.uri`, `ansible.builtin.command`, `ansible.builtin.set_fact` |
| 기능 | 클라우드 설정 일치, 백업 타이머, 복제·WAL 상태, 시스템 ID와 전체 백업 유무를 확인한다. |
