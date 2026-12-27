# backend/kustomization.yaml

<!-- routing-signature: Kustomization -->

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/backend/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | generatorOptions.annotations · backend-runtime의 REC_HOME_EXPLORATION_ENABLED=1, 게시 실행 ID REC_FALLBACK_LIVE_RUN_ID |
| 호출 | Deployment/backend와 기존 모델 선택 ConfigMap |
| 기능 | 생성 ConfigMap에 Prune=false와 IgnoreExtraneous를 지정해 이전 리비전을 보존한다. FastAPI 설정 ConfigMap과 해시 참조를 렌더링한다. |
