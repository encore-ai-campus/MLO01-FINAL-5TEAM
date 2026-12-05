# Kafka → Redis 온라인 피처 컨슈머

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/redis-consumer/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment` · `redis-consumer` |
| 파라미터 | 초기 파드 1개, `redis-consumer-run` ConfigMap, `frontend-env.REDIS_URL`, 사용자 상태·관심 피처 `compressed`, 외부 Kafka 브로커 3대, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `stream.py --stage redis --continuous --redis-direct --redis-direct-offsets kafka` |
| 기능 | 재생용 정제 이벤트를 소비해 Redis DB0에 피처를 반영하고 처리 위치를 Kafka에 커밋한다. |
