# ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [pgbackrest.conf.j2](../../../../../../srcs/ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `backup_s3_endpoint` · `backup_s3_region` · `backup_s3_bucket` · `backup_s3_access_key` · `backup_s3_secret_key` · `backup_s3_ca_file` · `backup_retention_full` · `postgresql_data_dir` · `postgresql_port` |
| 호출 | `urlsplit` · `default` |
| 기능 | template 등 templates 구성을 관리한다. |
