# kubernetes/ci-cd/frontend/web-agent.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [web-agent.yaml](../../../../../srcs/kubernetes/ci-cd/frontend/web-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `requests.cpu=250m` · `requests.memory=512Mi` · `limits.memory=1Gi` · `python` · `HOME` · `postgres` · `POSTGRES_DB` · `POSTGRES_USER` · `POSTGRES_PASSWORD` · `PGDATA` · `requests.memory=256Mi` · `limits.memory=512Mi` |
| 호출 | `jenkins/inbound-agent:jdk21` · `python:3.12-slim` · `postgres:18-alpine` |
| 기능 | `Pod`의 클러스터 리소스 구성을 정의한다. |
