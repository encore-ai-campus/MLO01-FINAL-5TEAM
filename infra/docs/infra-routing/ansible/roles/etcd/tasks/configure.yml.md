# configure.yml

- 경로 — [ansible/roles/etcd/tasks/configure.yml](../../../../../../srcs/ansible/roles/etcd/tasks/configure.yml)
- 시그니처 — etcd 초기 구성 기록 보존, etcd 설정 변경 미리 확인, etcd 순차 재시작 필요 기록 보존
- 파라미터 — `etcd_expected_manifest`, `etcd_manifest_file`, `etcd_config_dir`, `etcd_service_name`, `etcd_configuration_preview`, `etcd_service_was_running`, `etcd_pending_restart`, `etcd_restart_required`
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — etcd 초기 구성 기록 보존
