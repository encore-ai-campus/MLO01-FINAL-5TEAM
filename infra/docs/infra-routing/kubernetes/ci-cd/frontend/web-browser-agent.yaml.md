# kubernetes/ci-cd/frontend/web-browser-agent.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [web-browser-agent.yaml](../../../../../srcs/kubernetes/ci-cd/frontend/web-browser-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `requests.cpu=250m` · `requests.memory=512Mi` · `limits.memory=1Gi` · `docker` · `requests.cpu=1` · `requests.memory=1Gi` · `requests.ephemeral-storage=3Gi` · `limits.memory=4Gi` · `limits.ephemeral-storage=10Gi` |
| 호출 | `jenkins/inbound-agent:jdk21` · `docker:29-dind` |
| 기능 | `Pod`의 클러스터 리소스 구성을 정의한다. |
