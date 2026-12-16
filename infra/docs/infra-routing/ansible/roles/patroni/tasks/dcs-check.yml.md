# dcs-check.yml

- 경로 — [ansible/roles/patroni/tasks/dcs-check.yml](../../../../../../srcs/ansible/roles/patroni/tasks/dcs-check.yml)
- 시그니처 — Patroni 범위의 기존 etcd 키 조회, DCS 초기화 식별값과 로컬 DB 식별값 준비, DCS와 기존 로컬 기록의 소유 관계 확인
- 파라미터 — `patroni_dcs_query_endpoint`, `patroni_namespace`, `patroni_cluster_name`, `patroni_scope_keys`, `patroni_dcs_initialize`, `patroni_existing_system_ids`, `postgresql_inventory_group`, `patroni_existing_system_id` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — Patroni 범위의 기존 etcd 키 조회
