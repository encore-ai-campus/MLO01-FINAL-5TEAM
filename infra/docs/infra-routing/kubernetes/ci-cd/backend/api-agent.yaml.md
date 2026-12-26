# kubernetes/ci-cd/backend/api-agent.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [api-agent.yaml](../../../../../srcs/kubernetes/ci-cd/backend/api-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `redis` · `CI_REDIS_POD_UID` · `REDISCLI_AUTH` · `metadata.uid` · `redis-data` · `requests.cpu=50m` · `requests.memory=32Mi` · `limits.memory=128Mi` · `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `requests.cpu=250m` · `requests.memory=512Mi` · `limits.memory=1Gi` · `python` · `HOME` · `requests.cpu=500m` · `limits.memory=2Gi` · `postgres` · `POSTGRES_DB` · `POSTGRES_USER` · `POSTGRES_PASSWORD` · `PGDATA` · `requests.memory=256Mi` · `limits.memory=512Mi` |
| 호출 | `redis@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95` · `redis-server` · `redis-cli` · `jenkins/inbound-agent:jdk21` · `python:3.12-bookworm` · `postgres:18-alpine` |
| 기능 | 파드 UID를 사용해 검사 프로세스가 루프백 전용 임시 Redis에 연결하도록 구성한다. 메모리 볼륨을 사용하고 영속화는 끈다. `Pod`의 클러스터 리소스 구성을 정의한다. |
