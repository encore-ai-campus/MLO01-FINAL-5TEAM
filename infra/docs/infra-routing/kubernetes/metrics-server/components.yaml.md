# 클러스터 공용 Metrics Server

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/metrics-server/components.yaml) |
| 시그니처 | `Deployment/metrics-server`, `Service/metrics-server`, `APIService/v1beta1.metrics.k8s.io`, ServiceAccount 및 RBAC |
| 파라미터 | `kube-system`에 1개, CPU `100m`, 메모리 `200Mi`, 수집 주기 15초 |
| 호출 | 각 노드의 kubelet에서 CPU·메모리를 수집한다. 두 HPA는 Kubernetes 리소스 메트릭 API를 통해 CPU 지표를 조회한다. |
| 기능 | 프론트와 FastAPI의 독립적인 자동 확장 및 `kubectl top`에 최근 사용량을 제공한다. |
