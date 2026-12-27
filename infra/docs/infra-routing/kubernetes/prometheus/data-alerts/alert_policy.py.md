# kubernetes/prometheus/data-alerts/alert_policy.py

| 항목 | 내용 |
|---|---|
| 경로 | [alert_policy.py](../../../../../srcs/kubernetes/prometheus/data-alerts/alert_policy.py) |
| 시그니처 | `<module>` · `def load_policy(path=DEFAULT_POLICY)` · `def signal(identifier, level, reason, **details)` · `def result(signals, *, measured=..., gate=...)` · `def assess_quality(rows, policy)` · `def assess_drift(report, policy)` · `def assess(quality_rows, drift_report, policy)` |
| 파라미터 | 품질 행, 분포 보고서, 정책 파일 |
| 호출 | quality_summary.load_distribution_limits, drift_monitor.validate_policy |
| 기능 | 품질 검사 누락, 중복, 경계 초과와 드리프트를 판정한다. 표본 부족은 측정 불가로 구분한다. |
