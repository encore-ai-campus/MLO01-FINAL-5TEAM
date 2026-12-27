# kubernetes/prometheus/data-alerts/alert-policy.local.json

| 항목 | 내용 |
|---|---|
| 경로 | [alert-policy.local.json](../../../../../srcs/kubernetes/prometheus/data-alerts/alert-policy.local.json) |
| 시그니처 | `json` |
| 파라미터 | 최소 표본 1,000건, PSI, JS, 결측률 증가, 신규 범주 비율 |
| 호출 | local-limits.json, required_event_checks.txt |
| 기능 | 5개 입력 특성의 드리프트 시험 기준을 제공한다. 전달 경로는 dispatch.py에서 관리한다. |
