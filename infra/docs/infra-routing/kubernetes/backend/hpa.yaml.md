# FastAPI 백엔드 CPU 자동 확장

| 항목 | 내용 |
|---|---|
| 경로 | [hpa.yaml](../../../../srcs/kubernetes/backend/hpa.yaml) |
| 시그니처 | `autoscaling/v2 HorizontalPodAutoscaler` · `backend` |
| 파라미터 | 최소 2개, 최대 3개, CPU 요청량 대비 평균 사용률 목표 60% |
| 호출 | Metrics Server의 CPU 지표를 사용해 같은 네임스페이스의 `Deployment/backend` 복제 수를 조절한다. |
| 기능 | 추천·구매 전환 예측을 처리하는 FastAPI 파드를 확장하거나 축소한다. |
