# kubernetes/grafana/dashboards/overview.json

| 항목 | 내용 |
|---|---|
| 경로 | [overview.json](../../../../../srcs/kubernetes/grafana/dashboards/overview.json) |
| 시그니처 | `json` · `panel/2` · `panel/1` · `panel/3` · `panel/4` · `panel/7` · `panel/8` · `panel/5` · `panel/9` · `panel/6` · `panel/22501` · `panel/22503` · `panel/22502` · `panel/22504` · `panel/10` · `panel/22505` · `panel/11` |
| 파라미터 | team5-infra-overview, onprem-vm, aws-vm, 15분 조회, 10초 갱신, 2xx 응답 |
| 호출 | prometheus, histogram_quantile, rate, sum, min, time, count_values, label_join, label_replace, team5_vm_service_restarts_since_boot, up, team5_pg_client_connections, team5_pg_max_connections, team5_redis_consumer_lag_available |
| 기능 | 온프레미스와 AWS의 전체·응답 서버 수를 합산한다. 상단에서 환경을 선택하거나 환경별 응답/전체 카드를 눌러 상세 화면으로 이동한다. DB 접속률, Redis 밀림 측정 여부, 서비스별 수집률과 서버별 이력도 표시한다. |
