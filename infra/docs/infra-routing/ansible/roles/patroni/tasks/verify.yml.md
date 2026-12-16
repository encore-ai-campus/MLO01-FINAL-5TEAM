# verify.yml

- 경로 — [ansible/roles/patroni/tasks/verify.yml](../../../../../../srcs/ansible/roles/patroni/tasks/verify.yml)
- 시그니처 — 선택한 슬롯 동기화 서비스 상태 조회, 세 노드와 Primary 상태 확인, 각 노드의 SQL 역할·연결·버전 확인
- 파라미터 — `patroni_slotsync_status`, `patroni_slotsync_enabled`, `postgresql_bin_dir`, `postgresql_local_host`, `postgresql_port`, `postgresql_superuser`, `postgresql_superuser_password`, `patroni_sql_state` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 선택한 슬롯 동기화 서비스 상태 조회
