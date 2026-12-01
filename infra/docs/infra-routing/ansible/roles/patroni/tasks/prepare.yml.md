# prepare.yml

- 경로 — [ansible/roles/patroni/tasks/prepare.yml](../../../../../../srcs/ansible/roles/patroni/tasks/prepare.yml)
- 시그니처 — 상태 기록과 HA 구성의 비교 기준 준비, PostgreSQL 그룹의 명시 이름 목록 준비, 환경별 HBA 선행 규칙 반영
- 파라미터 — `postgresql_bin_dir`, `postgresql_data_dir`, `postgresql_version`, `postgresql_user`, `postgresql_group`, `postgresql_superuser`, `postgresql_port`, `postgresql_advertised_host` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 상태 기록과 HA 구성의 비교 기준 준비
