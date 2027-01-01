# team5-pg-failback.service

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_pg_failback/files/team5-pg-failback.service](../../../../../../srcs/ansible/roles/cloud_pg_failback/files/team5-pg-failback.service) |
| 시그니처 | `[Unit]`, `Description`, `After`, `[Service]`, `Type`, `User`, `StateDirectory`, `StateDirectoryMode`, `WorkingDirectory`, `ExecStart`, `TimeoutStartSec`, `NoNewPrivileges`, `ProtectSystem`, `ProtectHome` |
| 파라미터 | `User`, `StateDirectory` |
| 호출 | `python3`, `team5-pg-failback.py` |
| 기능 | postgres 계정으로 클라우드 전용 복귀 점검을 한 번 실행한다. |
