# kubernetes/redis-consumer/recovery-watcher.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [recovery-watcher.yaml](../../../../srcs/kubernetes/redis-consumer/recovery-watcher.yaml) |
| 시그니처 | `Deployment/redis-recovery-watcher` |
| 파라미터 | `apps/v1` · `default` · `replicas=1` · `watcher` · `DATA06_REDIS_URL` · `requests.cpu=50m` · `requests.memory=64Mi` · `limits.memory=256Mi` · `REDIS_URL` |
| 호출 | `seonghyeonjo2/final-project:data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c` · `team5-dockerhub` · `frontend-env` · `redis-saved-restart` · `delta-state` |
| 기능 | `Deployment/redis-recovery-watcher`의 클러스터 리소스 구성을 정의한다. |
