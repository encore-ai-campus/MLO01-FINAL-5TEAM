# record.yml

- 경로 — [ansible/roles/etcd/tasks/record.yml](../../../../../../srcs/ansible/roles/etcd/tasks/record.yml)
- 시그니처 — 기록 저장 전 etcd 전체 상태 검사, 기동한 etcd 저장소 확인, etcd 저장소가 실제 일반 파일인지 확인
- 파라미터 — `etcd_data_dir`, `etcd_started_database`, `etcd_name`, `etcd_own_status`, `etcd_initialized_file`, `etcd_local_initialized`
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 기록 저장 전 etcd 전체 상태 검사
