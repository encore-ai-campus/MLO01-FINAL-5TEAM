# kubernetes/ci-cd/dispatcher/plan-agent.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [plan-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/plan-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `requests.cpu=250m` · `requests.memory=512Mi` · `limits.memory=1Gi` · `python` · `HOME` · `requests.memory=256Mi` · `limits.memory=2Gi` |
| 호출 | `jenkins/inbound-agent:jdk21` · `python:3.12-bookworm` |
| 기능 | `Pod`의 클러스터 리소스 구성을 정의한다. |
