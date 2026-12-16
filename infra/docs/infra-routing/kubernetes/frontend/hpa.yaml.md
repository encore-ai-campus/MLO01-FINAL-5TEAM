# 프론트 CPU 자동 확장

| 항목 | 내용 |
|---|---|
| 경로 | [hpa.yaml](../../../../srcs/kubernetes/frontend/hpa.yaml) |
| 시그니처 | `autoscaling/v2 HorizontalPodAutoscaler` · `frontend` |
| 파라미터 | 최소 1개, 최대 3개, CPU 요청량 대비 평균 사용률 목표 60% |
| 호출 | Metrics Server가 제공하는 CPU 지표로 같은 네임스페이스의 `Deployment/frontend` 복제 수를 조절한다. |
| 기능 | Nginx와 Django가 함께 실행되는 프론트 파드를 확장하거나 축소한다. |
