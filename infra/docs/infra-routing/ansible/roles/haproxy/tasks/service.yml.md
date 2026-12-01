# service.yml

- 경로 — [ansible/roles/haproxy/tasks/service.yml](../../../../../../srcs/ansible/roles/haproxy/tasks/service.yml)
- 시그니처 — HAProxy 순차 적용 조건 확인, 남아 있는 HAProxy 적용 대기 기록 확인, 적용 전 HAProxy 구성 검증
- 파라미터 — `haproxy_config_dir`, `haproxy_pending`, `haproxy_binary`, `haproxy_config_file`, `haproxy_service_name`, `haproxy_bind_host`, `haproxy_start_timeout`, `haproxy_rw_port` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — HAProxy 순차 적용 조건 확인
