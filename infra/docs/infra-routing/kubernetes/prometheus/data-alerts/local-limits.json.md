# kubernetes/prometheus/data-alerts/local-limits.json

| 항목 | 내용 |
|---|---|
| 경로 | [local-limits.json](../../../../../srcs/kubernetes/prometheus/data-alerts/local-limits.json) |
| 시그니처 | `json` |
| 파라미터 | max, severity, 비율 0~1, 세션 p99 초 단위 |
| 호출 | quality_summary.load_distribution_limits |
| 기능 | 카테고리·브랜드·가격 결측률, 가격 0 비율 및 세션 시간의 품질 상한을 정의한다. |
