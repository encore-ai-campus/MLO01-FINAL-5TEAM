# validate.yml

- 경로 — [ansible/roles/patroni/tasks/validate.yml](../../../../../../srcs/ansible/roles/patroni/tasks/validate.yml)
- 시그니처 — 환경별 슬롯 동기화와 추가 설정 입력 검사, 슬롯 정리 허용 이름 검사, 추가 HBA 규칙의 한 줄 형식 검사
- 파라미터 — `patroni_slotsync_enabled`, `patroni_slotsync_interval`, `patroni_slotsync_allow`, `patroni_extra_pg_hba`, `patroni_dynamic_config_overrides`, `postgresql_major_version`, `patroni_dynamic_config`, `postgresql_inventory_group` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 환경별 슬롯 동기화와 추가 설정 입력 검사
