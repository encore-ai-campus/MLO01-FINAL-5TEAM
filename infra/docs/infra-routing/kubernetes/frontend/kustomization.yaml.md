# frontend/kustomization.yaml

<!-- routing-signature: Kustomization -->

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/frontend/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | generatorOptions.annotations · frontend-runtime의 SCREEN_BEHAVIOR_SCOPE=auto, REC_HOME_EXPLORATION_ENABLED=1 |
| 호출 | Deployment/frontend와 frontend-envoy |
| 기능 | 생성 ConfigMap에 Prune=false와 IgnoreExtraneous를 지정해 이전 리비전을 보존한다. 프론트 설정 ConfigMap과 해시 참조를 렌더링한다. |
