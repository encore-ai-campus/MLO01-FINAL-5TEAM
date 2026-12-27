# vm/monitoring/team5-pg-connections.sh

| 항목 | 내용 |
|---|---|
| 경로 | [team5-pg-connections.sh](../../../../srcs/vm/monitoring/team5-pg-connections.sh) |
| 시그니처 | `<script>` |
| 파라미터 | 로컬 소켓, DB postgres, statement_timeout 2000ms |
| 호출 | runuser, psql, pg_stat_activity, pg_is_in_recovery, mv |
| 기능 | 수집 세션을 제외한 접속 수, 한도, 역할, 성공 여부를 pg-connections.prom에 기록한다. |
