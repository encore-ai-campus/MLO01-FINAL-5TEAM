# main.yml

- 경로 — [ansible/roles/haproxy/defaults/main.yml](../../../../../../srcs/ansible/roles/haproxy/defaults/main.yml)
- 시그니처 — main.yml
- 파라미터 — `haproxy_version`, `haproxy_source_url`, `haproxy_source_sha256`, `haproxy_install_dir`, `haproxy_binary`, `haproxy_build_dir`, `haproxy_config_dir`, `haproxy_config_file` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — haproxy 역할의 공통 설정과 기본값을 정의한다. 일반 프로필의 쓰기 경로 기본값은 `haproxy_write_check_interval: 1s`, `haproxy_write_check_fast_interval: 500ms`, `haproxy_write_check_fall: 1`, `haproxy_write_check_rise: 1`이다.
