# team5-pg-backup-aws.service

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/files/team5-pg-backup-aws.service](../../../../../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup-aws.service) |
| 시그니처 | `[Unit]`, `Description`, `Wants`, `After`, `[Service]`, `Type`, `User`, `ExecStart` |
| 파라미터 | `User`, `ExecStart` |
| 호출 | `team5-pg-backup` |
| 기능 | 클라우드 PostgreSQL 호스트에서 postgres 계정으로 기존 정기 백업 프로그램을 실행한다. |
