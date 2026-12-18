# Jenkins CD 영속 기록 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [cd-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | jenkins-agent, UID·GID 1000, /var/lib/team5-success |
| 호출 | jenkins/inbound-agent:jdk21, python:3.12-bookworm, team5-cd-success |
| 기능 | CD 잡의 Python 컨테이너에 전용 PVC를 연결한다. |
