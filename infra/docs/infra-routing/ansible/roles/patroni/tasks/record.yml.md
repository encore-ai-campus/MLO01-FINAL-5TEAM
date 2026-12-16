# record.yml

- 경로 — [ansible/roles/patroni/tasks/record.yml](../../../../../../srcs/ansible/roles/patroni/tasks/record.yml)
- 시그니처 — 초기화 직후 실제 DB 시스템 식별자 조회, 초기화한 DB 시스템 식별자 보존, PostgreSQL 초기화 완료 기록 보존
- 파라미터 — `postgresql_bin_dir`, `postgresql_data_dir`, `patroni_initialized_control`, `patroni_initialized_system_id`, `patroni_cluster_name`, `patroni_name`, `patroni_config_dir`, `postgresql_user` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 초기화 직후 실제 DB 시스템 식별자 조회
