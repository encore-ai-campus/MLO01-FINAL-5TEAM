# kubernetes/prometheus/data-alerts/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../../srcs/kubernetes/prometheus/data-alerts/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | default, data-alerts-policy |
| 호출 | `components.yaml` · `dispatch.py` · `alert_policy.py` · `drift_monitor.py` · `quality_summary.py` · `alert-policy.local.json` · `local-limits.json` · `required_event_checks.txt` |
| 기능 | 평가 모듈과 기준 파일을 묶는다. 제출 도구 submit.py는 담당자 PC에서 실행한다. |
