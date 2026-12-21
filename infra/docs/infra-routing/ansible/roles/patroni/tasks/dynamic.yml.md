# dynamic.yml

- 경로 — [ansible/roles/patroni/tasks/dynamic.yml](../../../../../../srcs/ansible/roles/patroni/tasks/dynamic.yml)
- 시그니처 — 현재 동적 설정 조회, 중단 후 재실행도 구분할 수 있도록 실제 SQL 한도 조회, 실제 SQL 한도 보존
- 파라미터 — `patroni_leader_api`, `patroni_current_dynamic`, `postgresql_bin_dir`, `postgresql_local_host`, `postgresql_port`, `postgresql_superuser`, `postgresql_superuser_password`, `patroni_running_limits_sql` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 현재 동적 설정 조회
