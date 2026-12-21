# health.yml

- 경로 — [ansible/roles/etcd/tasks/health.yml](../../../../../../srcs/ansible/roles/etcd/tasks/health.yml)
- 시그니처 — etcd 전체 endpoint 상태 조회, etcd endpoint 건강 상태 조회, etcd 실제 membership 조회
- 파라미터 — `etcd_install_dir`, `etcd_query_endpoints`, `etcd_cli_timeout`, `etcd_endpoint_status`, `etcd_health_retries`, `etcd_health_delay`, `etcd_endpoint_health`, `etcd_member_list` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — etcd 전체 endpoint 상태 조회
