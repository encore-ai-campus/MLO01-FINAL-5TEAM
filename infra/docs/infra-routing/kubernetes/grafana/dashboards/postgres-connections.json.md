# kubernetes/grafana/dashboards/postgres-connections.json

| 항목 | 내용 |
|---|---|
| 경로 | [postgres-connections.json](../../../../../srcs/kubernetes/grafana/dashboards/postgres-connections.json) |
| 시그니처 | `json` · `panel/1` · `panel/2` · `panel/3` · `panel/4` · `panel/5` · `panel/6` · `panel/7` |
| 파라미터 | team5-pg-connections, 선택 시간 범위 |
| 호출 | team5_pg_client_connections, team5_pg_max_connections, team5_pg_sample_success, team5_pg_sample_timestamp_seconds, team5_pg_in_recovery |
| 기능 | 서버별 현재 접속, 표본 최대치, 한도, 역할 및 표본 상태를 조회한다. |
