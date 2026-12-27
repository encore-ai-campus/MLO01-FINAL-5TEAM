# kubernetes/grafana/dashboards/overview.json

| 항목 | 내용 |
|---|---|
| 경로 | [overview.json](../../../../../srcs/kubernetes/grafana/dashboards/overview.json) |
| 시그니처 | `json` · `panel/1` · `panel/2` · `panel/3` · `panel/4` · `panel/5` · `panel/6` · `panel/22501` · `panel/22502` · `panel/22503` · `panel/22504` · `panel/22505` |
| 파라미터 | team5-infra-overview, 15초 수집, 2xx 응답 |
| 호출 | prometheus, histogram_quantile, rate, sum, min, time, team5_vm_service_restarts_since_boot |
| 기능 | 기존 인프라 6개 패널과 p95, 대체율, Redis 지연, Kafka 밀림, 재시작 5개 패널을 표시한다. |
