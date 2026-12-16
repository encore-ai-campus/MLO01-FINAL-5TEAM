# apply.yml

- 경로 — [ansible/roles/patroni/tasks/apply.yml](../../../../../../srcs/ansible/roles/patroni/tasks/apply.yml)
- 시그니처 — 순차 적용 실행 조건 확인, 설정 반영 후 노드 상태 조회, 재시작할 노드의 현재 역할 확인
- 파라미터 — `patroni_restart_role`, `patroni_local_api`, `patroni_before_restart`, `patroni_restart_this_node`, `postgresql_bin_dir`, `postgresql_data_dir`, `patroni_control_names`, `patroni_replica_control` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 순차 적용 실행 조건 확인
