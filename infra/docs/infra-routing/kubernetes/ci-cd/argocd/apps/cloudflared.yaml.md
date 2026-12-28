# Cloudflare 터널 Argo CD 앱

| 항목 | 내용 |
|---|---|
| 경로 | [cloudflared.yaml](../../../../../../srcs/kubernetes/ci-cd/argocd/apps/cloudflared.yaml) |
| 시그니처 | `Application/cloudflared` |
| 파라미터 | `argoproj.io/v1alpha1` · `argocd` · `dev` · `default` |
| 호출 | `infra/srcs/kubernetes/cloudflared` |
| 기능 | dev의 cloudflared Kustomize 경로를 등록하는 Argo CD Application이다. 자동 동기화는 설정하지 않는다. |
