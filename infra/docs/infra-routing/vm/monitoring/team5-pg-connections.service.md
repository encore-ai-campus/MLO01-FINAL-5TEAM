# vm/monitoring/team5-pg-connections.service

| 항목 | 내용 |
|---|---|
| 경로 | [team5-pg-connections.service](../../../../srcs/vm/monitoring/team5-pg-connections.service) |
| 시그니처 | `[Unit]` · `Description` · `After` · `[Service]` · `Type` · `ExecStart` · `RuntimeDirectory` · `RuntimeDirectoryPreserve` · `ProtectSystem` · `ProtectHome` · `PrivateTmp` · `NoNewPrivileges` · `RestrictAddressFamilies` · `TimeoutStartSec` |
| 파라미터 | AF_UNIX, TimeoutStartSec 10s |
| 호출 | /usr/local/libexec/team5-pg-connections |
| 기능 | Patroni 기동 순서 이후 PostgreSQL 표본을 수집한다. |
