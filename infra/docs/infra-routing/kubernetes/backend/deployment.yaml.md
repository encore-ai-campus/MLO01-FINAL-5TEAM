# FastAPI 백엔드 Deployment

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/backend/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment` · `backend` |
| 파라미터 | [HPA](hpa.yaml.md)가 관리하는 파드 1~3개, 파드당 CPU `1400m`, 메모리 `1.6Gi`, Secret `backend-env`·`recommendation-token`, PVC `conversion-models`, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `backend:80`을 통한 Django 요청을 Uvicorn의 `http` 포트(8000)에서 수신한다. |
| 기능 | 추천과 구매 전환 예측 API를 제공한다. TCP 준비 상태 점검은 포트 연결을 확인한다. |
