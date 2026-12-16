# prepare.yml

- 경로 — [ansible/roles/etcd/tasks/prepare.yml](../../../../../../srcs/ansible/roles/etcd/tasks/prepare.yml)
- 시그니처 — etcd 대상 Linux 환경 확인, etcd 연결 목록 초기화, etcd 자기 노드의 내부 접속 주소 준비
- 파라미터 — `etcd_name`, `etcd_data_dir`, `etcd_bind_host`, `etcd_client_port`, `etcd_local_host`, `etcd_advertised_host`, `etcd_advertised_client_port`, `etcd_advertised_peer_port` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — etcd 대상 Linux 환경 확인
