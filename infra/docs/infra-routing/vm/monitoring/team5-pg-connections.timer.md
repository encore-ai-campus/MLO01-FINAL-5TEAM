# vm/monitoring/team5-pg-connections.timer

| 항목 | 내용 |
|---|---|
| 경로 | [team5-pg-connections.timer](../../../../srcs/vm/monitoring/team5-pg-connections.timer) |
| 시그니처 | `[Unit]` · `Description` · `[Timer]` · `OnBootSec` · `OnUnitActiveSec` · `AccuracySec` · `[Install]` · `WantedBy` |
| 파라미터 | OnBootSec 15s, OnUnitActiveSec 15s |
| 호출 | team5-pg-connections.service |
| 기능 | 15초마다 PostgreSQL 접속 수를 수집한다. |
