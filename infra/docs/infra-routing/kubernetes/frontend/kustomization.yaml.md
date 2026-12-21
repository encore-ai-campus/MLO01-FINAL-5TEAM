# frontend/kustomization.yaml

<!-- routing-signature: Kustomization -->

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/frontend/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | frontend-runtime의 SCREEN_BEHAVIOR_SCOPE=auto, REC_HOME_EXPLORATION_ENABLED=1 |
| 호출 | Deployment/frontend와 frontend-envoy |
| 기능 | 프론트 설정 ConfigMap과 해시 참조를 렌더링한다. |
