# kubernetes/ci-cd/backend/api-agent.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [api-agent.yaml](../../../../../srcs/kubernetes/ci-cd/backend/api-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `requests.cpu=250m` · `requests.memory=512Mi` · `limits.memory=1Gi` · `python` · `HOME` · `requests.cpu=500m` · `limits.memory=2Gi` · `postgres` · `POSTGRES_DB` · `POSTGRES_USER` · `POSTGRES_PASSWORD` · `PGDATA` · `requests.memory=256Mi` · `limits.memory=512Mi` |
| 호출 | `jenkins/inbound-agent:jdk21` · `python:3.12-bookworm` · `postgres:18-alpine` |
| 기능 | `Pod`의 클러스터 리소스 구성을 정의한다. |
