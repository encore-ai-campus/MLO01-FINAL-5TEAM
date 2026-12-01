# standby-slots-sync

- 경로 — [ansible/roles/patroni/files/standby-slots-sync](../../../../../../srcs/ansible/roles/patroni/files/standby-slots-sync)
- 시그니처 — `standby-slots-sync [--drain-logical]`
- 파라미터 — `PATRONI_REST_URL`, `PSQL`, `STALE_SLOT_ALLOW`, libpq 접속 환경 변수
- 호출 — Patroni 역할의 슬롯 동기화 서비스, Patroni 종료 전 훅
- 기능 — 스트리밍 중인 대기 DB에 맞춰 Primary의 슬롯 설정을 갱신하고, 대기 DB에 남은 관리 대상 슬롯을 정리한다.
