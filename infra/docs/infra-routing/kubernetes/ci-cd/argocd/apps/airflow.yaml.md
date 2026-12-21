# kubernetes/ci-cd/argocd/apps/airflow.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [airflow.yaml](../../../../../../srcs/kubernetes/ci-cd/argocd/apps/airflow.yaml) |
| 시그니처 | `Application/airflow` |
| 파라미터 | `argoproj.io/v1alpha1` · `argocd` · `dev` · `default` · `syncOptions` |
| 호출 | `infra/srcs/kubernetes/airflow` |
| 기능 | `Application/airflow`가 추적할 Git 경로와 배포 대상을 지정한다. |
