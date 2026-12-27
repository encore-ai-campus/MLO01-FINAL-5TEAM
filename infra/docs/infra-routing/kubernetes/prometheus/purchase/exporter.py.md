# kubernetes/prometheus/purchase/exporter.py

| 항목 | 내용 |
|---|---|
| 경로 | [exporter.py](../../../../../srcs/kubernetes/prometheus/purchase/exporter.py) |
| 시그니처 | `<module>` · `def read_hour(folder, start, flat=...)` · `def weighted_ap(labels, scores, weights)` · `def weighted_brier(labels, scores, weights)` · `def evaluate(rows, start)` · `def registry(folder, window, flat=...)` |
| 파라미터 | --folder, --window, --bind, --flat |
| 호출 | export-report.json, prediction_outcomes, pyarrow, prometheus_client |
| 기능 | 실행·모델·스냅샷과 정답 파일을 검증한 뒤 방문별 가중치를 적용해 AP, Brier, 방문 수, 평가 가능 여부를 내보낸다. |
