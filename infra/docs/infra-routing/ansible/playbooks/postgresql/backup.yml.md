# PostgreSQL 백업 배포

`postgresql_backup_enabled: true`를 지정해 [클러스터 플레이북](postgresql.yml.md)을 실행합니다. pgBackRest 저장소 구성, WAL 아카이브, 최초 전체 백업 확인 후 타이머를 활성화합니다. [저장소 변수 예시](../../../../../srcs/ansible/inventories/onprem/backup-vars.example.yml)

[소스 파일](../../../../../srcs/ansible/playbooks/postgresql/backup.yml)
