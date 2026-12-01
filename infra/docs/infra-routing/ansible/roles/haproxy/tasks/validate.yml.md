# validate.yml

- 경로 — [ansible/roles/haproxy/tasks/validate.yml](../../../../../../srcs/ansible/roles/haproxy/tasks/validate.yml)
- 시그니처 — HAProxy 그룹과 기본 입력 확인, HAProxy 포트와 상태 검사 횟수 확인, HAProxy 시간값 확인
- 파라미터 — `haproxy_inventory_group`, `postgresql_inventory_group`, `haproxy_version`, `haproxy_source_sha256`, `haproxy_source_url`, `haproxy_bind_host`, `haproxy_cdc_profile`, `haproxy_service_name` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — HAProxy 그룹과 기본 입력 확인
