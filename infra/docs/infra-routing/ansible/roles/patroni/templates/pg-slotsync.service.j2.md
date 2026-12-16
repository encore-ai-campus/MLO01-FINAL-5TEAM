# pg-slotsync.service.j2

- 경로 — [ansible/roles/patroni/templates/pg-slotsync.service.j2](../../../../../../srcs/ansible/roles/patroni/templates/pg-slotsync.service.j2)
- 시그니처 — pg-slotsync.service.j2
- 파라미터 — `patroni_service_name`, `postgresql_user`, `postgresql_group`, `patroni_slotsync_interval`
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — pg-slotsync.service 파일을 대상 서버에 맞게 렌더링한다.
