# kubernetes/prometheus/purchase/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../../srcs/kubernetes/prometheus/purchase/components.yaml) |
| 시그니처 | `Deployment/purchase-exporter` · `Service/purchase-exporter` |
| 파라미터 | default, UTC 평가 시각, /snapshot, 9112/metrics |
| 호출 | purchase-exporter-code, delta-state, data06 이미지 |
| 기능 | 공유 PVC의 정답 자료를 읽기 전용으로 마운트하고 지정한 한 시간의 성능만 제공한다. |
