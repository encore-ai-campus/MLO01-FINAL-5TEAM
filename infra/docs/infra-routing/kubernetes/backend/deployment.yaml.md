# FastAPI 백엔드 Deployment

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/backend/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment` · `backend` |
| 파라미터 | [HPA](hpa.yaml.md)가 관리하는 파드 2~3개, 파드당 CPU `1400m`, 메모리 `1.6Gi`, Secret `backend-env`·`recommendation-token`, PVC `conversion-models`, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `backend:80`을 통한 Django 요청을 Uvicorn의 `http` 포트(8000)에서 수신한다. |
| 기능 | 추천과 구매 전환 예측 API를 제공한다. 인증된 추천 모델 버전 조회가 성공한 파드만 트래픽을 받는다. |
| 순위 선택 | 새 모델은 RustFS 모델 묶음의 순위 선택 파일과 비교 결과를 검증한다. 레거시 `rec-2026.12.03-1`만 `REC_LEGACY_SELECTION_MODEL_VERSION` 및 기존 ConfigMap의 파일·SHA-256을 사용한다. |
