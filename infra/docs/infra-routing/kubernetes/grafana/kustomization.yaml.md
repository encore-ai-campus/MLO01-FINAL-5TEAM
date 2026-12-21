# kubernetes/grafana/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/grafana/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `kustomize.config.k8s.io/v1beta1` |
| 호출 | `components.yaml` · `dashboards/overview.json` · `dashboards/onprem.json` · `dashboards/app-groups.json` · `dashboards/aws.json` · `dashboards/vms.json` · `dashboards/vm-detail.json` · `dashboards/workloads.json` |
| 기능 | `Kustomization`의 구성 파일과 패치 참조를 묶는다. |
