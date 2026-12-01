# verify.yml

- 경로 — [ansible/roles/haproxy/tasks/verify.yml](../../../../../../srcs/ansible/roles/haproxy/tasks/verify.yml)
- 시그니처 — HAProxy 서비스 실행 상태 조회, 현재 HAProxy 설정 구문 확인, HAProxy 읽기·쓰기 수신 확인
- 파라미터 — `haproxy_service_name`, `haproxy_running`, `haproxy_binary`, `haproxy_config_file`, `haproxy_bind_host`, `haproxy_start_timeout`, `haproxy_rw_port`, `haproxy_ro_port`
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — HAProxy 서비스 실행 상태 조회
