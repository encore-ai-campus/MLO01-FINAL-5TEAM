# Grafana

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/grafana/components.yaml) |
| 시그니처 | `kube-system/grafana` Deployment·Service, `grafana-datasources` ConfigMap, `grafana-data` PVC |
| 파라미터 | 파드 1개, CPU `250m`, 메모리 `1536Mi`, 데이터 PVC `1Gi`, 초기 관리자 Secret `grafana-admin` |
| 호출 | 기본 데이터 소스 `prometheus`가 [Prometheus Service](../prometheus/components.yaml.md)의 `http://prometheus.kube-system.svc:9090`을 조회한다. |
| 기능 | Grafana의 3000 포트에서 그룹별 CPU·메모리와 상세 화면을 제공한다. [Kustomize 설정](../../../../srcs/kubernetes/grafana/kustomization.yaml)이 [대시보드 JSON](../../../../srcs/kubernetes/grafana/dashboards/)을 ConfigMap으로 로드한다. |
