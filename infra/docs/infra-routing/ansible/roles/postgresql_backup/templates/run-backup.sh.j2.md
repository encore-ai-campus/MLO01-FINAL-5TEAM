# run-backup.sh.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/templates/run-backup.sh.j2](../../../../../../srcs/ansible/roles/postgresql_backup/templates/run-backup.sh.j2) |
| 시그니처 | `template` |
| 파라미터 | `cloud_pg_validated`, `postgresql_bin_dir`, `postgresql_port` |
| 호출 | `flock`, `psql`, `pgbackrest`, `default`, `quote`, `int` |
| 기능 | 클라우드에서는 복귀 잠금을 얻은 뒤 현재 Primary에서만 일요일 전체 백업 또는 증분 백업을 실행한다. |
