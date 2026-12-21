# kubernetes/ci-cd/argocd/apps/replay.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [replay.yaml](../../../../../../srcs/kubernetes/ci-cd/argocd/apps/replay.yaml) |
| 시그니처 | `Application/replay` |
| 파라미터 | `argoproj.io/v1alpha1` · `argocd` · `dev` · `default` |
| 호출 | `infra/srcs/kubernetes/replay` |
| 기능 | `Application/replay`가 추적할 Git 경로와 배포 대상을 지정한다. |
