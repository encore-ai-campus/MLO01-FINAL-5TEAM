# vm/monitoring/team5-storage-restarts@.service

| 항목 | 내용 |
|---|---|
| 경로 | [team5-storage-restarts@.service](../../../../srcs/vm/monitoring/team5-storage-restarts@.service) |
| 시그니처 | `[Unit]` · `Description` · `[Service]` · `Type` · `ExecStart` · `RuntimeDirectory` · `RuntimeDirectoryPreserve` · `ProtectSystem` · `ProtectHome` · `PrivateTmp` · `NoNewPrivileges` · `TimeoutStartSec` |
| 파라미터 | %i 서비스명, TimeoutStartSec 15s |
| 호출 | /usr/local/libexec/team5-storage-restarts.py %i.service |
| 기능 | VM별 대상 서비스의 기동 기록을 읽는 oneshot 작업이다. |
