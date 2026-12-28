# kubernetes/airflow/task/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../../srcs/kubernetes/airflow/task/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `kustomize.config.k8s.io/v1beta1` |
| 호출 | `daily-task.yaml=pod-template.yaml` |
| 기능 | `Kustomization`의 구성 파일과 패치 참조를 묶는다. |
