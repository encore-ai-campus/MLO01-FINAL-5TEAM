# 추천 API 순차 배포

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/backend/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment backend` |
| 파라미터 | backend-env와 추천 토큰, HPA 2~3개 |
| 호출 | Django에서 backend Service를 거쳐 FastAPI를 호출한다. |
| 기능 | /metrics 준비 상태를 10초 유지하고 추가 1개, 중단 허용 0개로 교체한다. 종료 유예는 60초다. |
