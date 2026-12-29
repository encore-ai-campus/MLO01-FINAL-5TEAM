# team5-pg-failback.timer

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_pg_failback/files/team5-pg-failback.timer](../../../../../../srcs/ansible/roles/cloud_pg_failback/files/team5-pg-failback.timer) |
| 시그니처 | `[Unit]`, `Description`, `[Timer]`, `OnActiveSec`, `OnUnitInactiveSec`, `AccuracySec`, `[Install]`, `WantedBy` |
| 파라미터 | `OnActiveSec`, `OnUnitInactiveSec` |
| 호출 | `team5-pg-failback.service` |
| 기능 | 기동 후 및 각 검사 종료 후 30초가 지나면 복귀 조건을 평가한다. |
