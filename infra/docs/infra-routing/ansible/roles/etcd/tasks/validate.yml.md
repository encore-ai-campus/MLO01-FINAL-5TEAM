# validate.yml

- 경로 — [ansible/roles/etcd/tasks/validate.yml](../../../../../../srcs/ansible/roles/etcd/tasks/validate.yml)
- 시그니처 — etcd 전체 멤버 입력 확인, etcd 노드별 주소와 경로 입력 확인, etcd 포트 범위 확인
- 파라미터 — `etcd_inventory_group`, `etcd_cluster_token`, `etcd_auth_mode`, `etcd_version`, `etcd_download_checksum`, `etcd_name`, `etcd_advertised_host`, `etcd_bind_host` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — etcd 전체 멤버 입력 확인
