# kubernetes/prometheus/data-alerts/drift_monitor.py

| 항목 | 내용 |
|---|---|
| 경로 | [drift_monitor.py](../../../../../srcs/kubernetes/prometheus/data-alerts/drift_monitor.py) |
| 시그니처 | `<module>` · `def validate_policy(policy)` · `def numeric(value)` · `def category(value)` · `def fit_reference(rows, features, *, bins=..., top_k=...)` · `def distribution_metrics(left, right, alpha)` · `def compare(rows, reference, policy)` |
| 파라미터 | 기준 표본, 당일 표본, 수치형·범주형 특성, 평활화 계수 |
| 호출 | math, bisect, Counter |
| 기능 | 분포 비교 기준을 검증하고 특성별 분포 차이, 결측률 변화 및 신규 범주 비율을 계산한다. |
