# service.yml

- 경로 — [ansible/roles/patroni/tasks/service.yml](../../../../../../srcs/ansible/roles/patroni/tasks/service.yml)
- 시그니처 — Patroni 현재 서비스 상태 조회, Patroni 설정 반영 대기 기록 조회, Patroni 설정 반영 대기 기록 형식 확인
- 파라미터 — `patroni_services_before_apply`, `patroni_config_dir`, `patroni_pending_reload`, `patroni_service_name`, `patroni_local_api`, `patroni_node_status`, `patroni_health_retries`, `patroni_health_delay` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — Patroni 현재 서비스 상태 조회
