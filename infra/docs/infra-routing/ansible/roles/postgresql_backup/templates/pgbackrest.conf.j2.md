# pgbackrest.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2](../../../../../../srcs/ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `cloud_pg_validated`, `postgresql_data_dir`, `postgresql_port`, `backup_s3_bucket`, `backup_retention_full`, `backup_s3_endpoint`, `backup_s3_region`, `backup_s3_access_key`, `backup_s3_secret_key`, `backup_s3_ca_file` |
| 호출 | `pgbackrest`, `default`, `urlsplit` |
| 기능 | AWS에서는 전용 서울 버킷과 IAM 임시 인증·전체 2세트 보관을 지정한다. VM에서는 기존 RustFS 설정을 유지한다. |
