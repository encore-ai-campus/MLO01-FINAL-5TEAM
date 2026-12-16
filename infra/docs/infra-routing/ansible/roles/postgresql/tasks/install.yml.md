# install.yml

- 경로 — [ansible/roles/postgresql/tasks/install.yml](../../../../../../srcs/ansible/roles/postgresql/tasks/install.yml)
- 시그니처 — PostgreSQL 패키지 검사 선행 여부 확인, 저장소 준비 도구와 PostgreSQL 공통 관리 패키지 설치, 배포판 기본 PostgreSQL 클러스터 자동 생성 비활성화
- 파라미터 — `postgresql_missing_packages`, `postgresql_pgdg_key_path`, `postgresql_pgdg_key_url`, `postgresql_pgdg_key_info`, `postgresql_pgdg_key_fingerprint`, `postgresql_pgdg_repo_url`, `postgresql_pgdg_source`, `postgresql_version` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — PostgreSQL 패키지 검사 선행 여부 확인
