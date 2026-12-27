# kubernetes/grafana/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/grafana/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | kube-system, grafana-dashboards |
| 호출 | `components.yaml` · `dashboards/overview.json` · `dashboards/onprem.json` · `dashboards/app-groups.json` · `dashboards/aws.json` · `dashboards/vms.json` · `dashboards/vm-detail.json` · `dashboards/workloads.json` · `dashboards/postgres-connections.json` · `dashboards/recommendation.json` |
| 기능 | 추천 성능을 포함한 대시보드 9개를 파일로 등록한다. 시연 대시보드는 별도로 가져온다. |
