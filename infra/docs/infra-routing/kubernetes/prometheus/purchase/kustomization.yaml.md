# kubernetes/prometheus/purchase/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../../srcs/kubernetes/prometheus/purchase/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | default, purchase-exporter-code |
| 호출 | `components.yaml` · `exporter.py` |
| 기능 | 계산 코드를 ConfigMap으로 묶고 구매 성능 수집기에 마운트한다. |
