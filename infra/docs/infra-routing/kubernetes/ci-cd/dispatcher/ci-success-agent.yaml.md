# Jenkins CI 성공 기록 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [ci-success-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/ci-success-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `jenkins-agent` · UID·GID 1000 · `/var/lib/team5-success` · jnlp/Python CPU 요청 각각 100m |
| 호출 | `jenkins/inbound-agent:jdk21` · `python:3.12-bookworm` · `team5-ci-success` |
| 기능 | 게시 전 검사와 게시 결과 기록에 사용할 CI PVC를 Python 컨테이너에 명시적으로 마운트한다. |
