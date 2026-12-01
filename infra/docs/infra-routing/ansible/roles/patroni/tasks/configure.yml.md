# configure.yml

- 경로 — [ansible/roles/patroni/tasks/configure.yml](../../../../../../srcs/ansible/roles/patroni/tasks/configure.yml)
- 시그니처 — Patroni 설정 디렉터리 준비, 홈서버 슬롯 동기화 도구 준비, 최초 기동 이전에 클러스터 식별 기록 보존
- 파라미터 — `patroni_config_dir`, `postgresql_user`, `postgresql_group`, `patroni_slotsync_enabled`, `patroni_slotsync_preview`, `patroni_slotsync_script_preview`, `patroni_expected_manifest`, `patroni_service_name` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — Patroni 설정 디렉터리 준비
