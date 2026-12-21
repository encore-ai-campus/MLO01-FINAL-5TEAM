# 추천 API 순차 배포

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/backend/deployment.yaml) |
| 시그니처 | `Deployment/backend` |
| 파라미터 | backend-env와 추천 토큰, 요청량 500m·1Gi, HPA 2~3개, envFrom으로 받는 `backend-runtime`의 `REC_HOME_EXPLORATION_ENABLED`와 `REC_FALLBACK_LIVE_RUN_ID` |
| 호출 | Django의 Envoy가 backend-headless의 FastAPI 파드에 연결한다. |
| 기능 | /metrics 준비 상태를 10초 유지하고 추가 1개, 중단 허용 0개로 교체한다. 종료 유예는 60초다. |
