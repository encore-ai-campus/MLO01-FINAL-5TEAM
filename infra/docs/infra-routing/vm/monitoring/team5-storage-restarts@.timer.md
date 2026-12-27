# vm/monitoring/team5-storage-restarts@.timer

| 항목 | 내용 |
|---|---|
| 경로 | [team5-storage-restarts@.timer](../../../../srcs/vm/monitoring/team5-storage-restarts@.timer) |
| 시그니처 | `[Unit]` · `Description` · `[Timer]` · `OnBootSec` · `OnUnitActiveSec` · `AccuracySec` · `[Install]` · `WantedBy` |
| 파라미터 | OnBootSec 20s, OnUnitActiveSec 20s |
| 호출 | team5-storage-restarts@.service |
| 기능 | 지정한 서비스의 재시작 표본을 주기적으로 갱신한다. |
