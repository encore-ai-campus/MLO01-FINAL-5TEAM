# kubernetes/prometheus/kube-state-metrics.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kube-state-metrics.yaml](../../../../srcs/kubernetes/prometheus/kube-state-metrics.yaml) |
| 시그니처 | `ServiceAccount/kube-state-metrics` · `ClusterRole/team5-kube-state-metrics` · `ClusterRoleBinding/team5-kube-state-metrics` · `Deployment/kube-state-metrics` · `Service/kube-state-metrics` |
| 파라미터 | `v1` · `kube-system` · `rbac.authorization.k8s.io/v1` · `list` · `watch` · `pods` · `apps/v1` · `replicas=1` · `serviceAccountName=kube-state-metrics` · `kube-state-metrics` · `requests.cpu=50m` · `requests.memory=64Mi` · `containerPort=8080` · `port=8081` · `port=8080` · `targetPort=metrics` |
| 호출 | `team5-kube-state-metrics` · `kube-state-metrics` · `registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0` · `app=kube-state-metrics` |
| 기능 | `ServiceAccount/kube-state-metrics` · `ClusterRole/team5-kube-state-metrics` · `ClusterRoleBinding/team5-kube-state-metrics` · `Deployment/kube-state-metrics`의 클러스터 리소스 구성을 정의한다. |
