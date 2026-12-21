# kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [airflow-task-release.yaml](../../../../../../srcs/kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml) |
| 시그니처 | `Application/airflow-task-release` |
| 파라미터 | `argoproj.io/v1alpha1` · `argocd` · `dev` · `default` |
| 호출 | `infra/srcs/kubernetes/airflow/task` |
| 기능 | `Application/airflow-task-release`가 추적할 Git 경로와 배포 대상을 지정한다. |
