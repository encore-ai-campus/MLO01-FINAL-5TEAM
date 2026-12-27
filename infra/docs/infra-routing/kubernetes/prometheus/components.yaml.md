# kubernetes/prometheus/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/prometheus/components.yaml) |
| 시그니처 | `ServiceAccount/prometheus` · `ClusterRole/team5-prometheus-kubelet` · `ClusterRoleBinding/team5-prometheus-kubelet` · `Role/prometheus-process-exporter-discovery` · `RoleBinding/prometheus-process-exporter-discovery` · `ConfigMap/prometheus-config` · `PersistentVolumeClaim/prometheus-data` · `Deployment/prometheus` · `Service/prometheus` |
| 파라미터 | kube-system, 15초, prometheus-data 5Gi, 9090 |
| 호출 | prometheus.yml, workload-rules.yml, conversion-request-alerts.yml, obs273-alertmanager.kube-system.svc:9093 |
| 기능 | 노드와 워커, API, 예측 워커, Redis, 저장소 서비스 등 10개 작업을 수집하고 5개 경보를 평가한다. |
