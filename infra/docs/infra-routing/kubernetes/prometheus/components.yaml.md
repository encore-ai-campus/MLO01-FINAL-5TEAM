# kubernetes/prometheus/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/prometheus/components.yaml) |
| 시그니처 | `ServiceAccount/prometheus` · `ClusterRole/team5-prometheus-kubelet` · `ClusterRoleBinding/team5-prometheus-kubelet` · `Role/prometheus-process-exporter-discovery` · `RoleBinding/prometheus-process-exporter-discovery` · `ConfigMap/prometheus-config` · `PersistentVolumeClaim/prometheus-data` · `Deployment/prometheus` · `Service/prometheus` |
| 파라미터 | kube-system, 15초, prometheus-data 5Gi, 9090 |
| 호출 | prometheus.yml, workload-rules.yml, conversion-request-alerts.yml, purchase-alerts.yml, obs273-alertmanager.kube-system.svc:9093 |
| 기능 | 11개 수집 작업을 등록하고 기록 규칙 5개와 경보 규칙 6개를 평가한다. 구매 성능은 별도 시험 구간을 사용한다. |
