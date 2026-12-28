# 프론트 순차 배포

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/frontend/deployment.yaml) |
| 시그니처 | `Deployment/frontend` |
| 파라미터 | Django·Nginx, 정적 파일 초기화, 요청량 합계 300m·352Mi, HPA 2~3개, envFrom으로 받는 `frontend-runtime`의 `SCREEN_BEHAVIOR_SCOPE`와 `REC_HOME_EXPLORATION_ENABLED` |
| 호출 | 프론트 Service에서 Nginx를 거쳐 Django로 요청한다. |
| 기능 | 준비 후 10초 유지, 추가 1개, 중단 허용 0개로 교체한다. 종료 유예는 60초다. |
