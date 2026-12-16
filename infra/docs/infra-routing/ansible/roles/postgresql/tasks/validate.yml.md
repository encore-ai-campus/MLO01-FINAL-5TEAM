# validate.yml

- 경로 — [ansible/roles/postgresql/tasks/validate.yml](../../../../../../srcs/ansible/roles/postgresql/tasks/validate.yml)
- 시그니처 — PostgreSQL 대상 OS와 아키텍처 확인, PostgreSQL 버전과 서비스 계정 확인, PGDG PostgreSQL 실행 파일 경로 확인
- 파라미터 — `postgresql_major_version`, `postgresql_version`, `postgresql_user`, `postgresql_group`, `postgresql_pgdg_key_fingerprint`, `postgresql_pgdg_key_url`, `postgresql_pgdg_repo_url`, `postgresql_bin_dir` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — PostgreSQL 대상 OS와 아키텍처 확인
