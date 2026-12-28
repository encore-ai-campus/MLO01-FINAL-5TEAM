# Jenkins CD 영속 기록 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [cd-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | jenkins-agent, UID·GID 1000, /var/lib/team5-success, /var/lib/team5-published (readOnly) |
| 호출 | jenkins/inbound-agent:jdk21, python:3.12-bookworm, team5-cd-success, team5-ci-success |
| 기능 | Python 컨테이너에 CI 게시 기록은 읽기 전용으로 마운트한다. CD 잡의 Python 컨테이너에 전용 PVC를 연결한다. |
