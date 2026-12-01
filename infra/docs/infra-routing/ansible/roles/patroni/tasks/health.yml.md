# health.yml

- 경로 — [ansible/roles/patroni/tasks/health.yml](../../../../../../srcs/ansible/roles/patroni/tasks/health.yml)
- 시그니처 — Patroni 클러스터 상태 조회, 현재 Primary 주소 준비, 클러스터 노드 목록 대조
- 파라미터 — `patroni_local_api`, `patroni_cluster_status`, `patroni_health_retries`, `patroni_health_delay`, `patroni_leader_api`, `patroni_observed_leader`, `patroni_name`, `patroni_observed_names` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — Patroni 클러스터 상태 조회
