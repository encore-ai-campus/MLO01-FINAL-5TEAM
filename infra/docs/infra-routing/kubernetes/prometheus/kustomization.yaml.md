# kubernetes/prometheus/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/prometheus/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | kustomize.config.k8s.io/v1beta1 |
| 호출 | components.yaml, kube-state-metrics.yaml, metrics-services.yaml, alertmanager-discord.yaml, alertmanager.yaml, redis-lag.yaml, redis-lag.py=redis_lag.py |
| 기능 | 수집 설정과 서비스, Redis 수집기 코드 ConfigMap을 묶는다. |
