# Cloudflare 터널과 Envoy 설정

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/cloudflared/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | resources, configMapGenerator, generatorOptions.annotations |
| 호출 | deployment.yaml, config/envoy.yaml |
| 기능 | Cloudflare 터널과 Envoy 설정을 렌더링한다. 생성 ConfigMap에 Prune=false와 IgnoreExtraneous를 지정해 이전 리비전을 보존한다. |
