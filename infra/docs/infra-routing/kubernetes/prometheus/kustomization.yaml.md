# kubernetes/prometheus/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/prometheus/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | kustomize.config.k8s.io/v1beta1 |
| 호출 | `components.yaml` · `kube-state-metrics.yaml` · `metrics-services.yaml` · `alertmanager-discord.yaml` · `alertmanager.yaml` · `../discord-notifier/embed` · `redis-lag.yaml` · `purchase` · `data-alerts` · `redis-lag.py=redis_lag.py` |
| 기능 | 수집기와 규칙, 브리지, 구매 성능 및 일별 데이터 평가기를 구성한다. 전체 적용 시 다른 배포도 함께 변경될 수 있다. |
