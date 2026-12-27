# kubernetes/prometheus/data-alerts/quality_summary.py

| 항목 | 내용 |
|---|---|
| 경로 | [quality_summary.py](../../../../../srcs/kubernetes/prometheus/data-alerts/quality_summary.py) |
| 시그니처 | `<module>` · `def load_distribution_limits(path=DEFAULT_LIMITS)` · `def check_row(check_id, metrics, threshold, result, severity=...)` · `def summarize_checks(rows, elapsed, memory)` |
| 파라미터 | 검사 ID, 측정값, 분포 상한 |
| 호출 | local-limits.json, load_distribution_limits, check_row |
| 기능 | 허용 범위와 심각도를 검사하고 일별 품질 측정값을 검사 행으로 정리한다. |
