# kubernetes/prometheus/data-alerts/submit.py

| 항목 | 내용 |
|---|---|
| 경로 | [submit.py](../../../../../srcs/kubernetes/prometheus/data-alerts/submit.py) |
| 시그니처 | `<module>` · `def kubectl(*arguments, content=...)` · `def verified_snapshot(job, data)` · `def submit(job_name, data, publish=...)` · `def submit.order(x)` |
| 파라미터 | job, report, --publish |
| 호출 | kubectl get job, kubectl exec, data-alerts-published |
| 기능 | 완료된 게시 Job과 보고서를 대조하고 기본 동작으로 미리보기를 실행한다. 명시적으로 게시할 때만 선택한 보고서를 갱신한다. |
