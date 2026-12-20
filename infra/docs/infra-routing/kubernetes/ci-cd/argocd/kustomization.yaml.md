# kubernetes/ci-cd/argocd/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `kustomize.config.k8s.io/v1beta1` |
| 호출 | `namespace.yaml` · `https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.4/manifests/install.yaml` |
| 기능 | `Kustomization`의 구성 파일과 패치 참조를 묶는다. |
