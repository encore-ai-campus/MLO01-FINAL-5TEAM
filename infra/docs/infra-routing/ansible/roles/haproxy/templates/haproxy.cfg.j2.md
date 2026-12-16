# haproxy.cfg.j2

- 경로 — [ansible/roles/haproxy/templates/haproxy.cfg.j2](../../../../../../srcs/ansible/roles/haproxy/templates/haproxy.cfg.j2)
- 시그니처 — haproxy.cfg.j2
- 파라미터 — `haproxy_cdc_profile`, `haproxy_timeout_connect`, `haproxy_timeout_client`, `haproxy_timeout_server`, `haproxy_rw_port`, `haproxy_ro_port`, `haproxy_bind_host`, `haproxy_check_interval` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — haproxy.cfg 파일을 대상 서버에 맞게 렌더링한다. 일반 프로필의 쓰기 경로는 `haproxy_write_check_interval`, `haproxy_write_check_fast_interval`, `haproxy_write_check_fall`, `haproxy_write_check_rise`를 사용하며 `on-marked-down shutdown-sessions`로 제외된 서버의 연결을 정리한다. 읽기와 CDC 프로필은 기존 상태 검사 변수를 사용한다.
