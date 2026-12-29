# Jenkins CD 영속 기록 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [cd-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | jenkins-agent, UID·GID 1000, /var/lib/team5-success, /var/lib/team5-published (readOnly) |
| 호출 | jenkins/inbound-agent:jdk21, mcr.microsoft.com/devcontainers/python:3.12-bookworm@sha256:810cf704128b9d4fa64dc14576335655340871e7a2c046bb08f7952549cb92c5, team5-cd-success, team5-ci-success |
| 기능 | Python 이미지의 UID 1000(vscode) 계정으로 SSH를 실행한다. 권한 상승을 차단하고 Linux capability를 모두 제거한다. CI 게시 기록은 읽기 전용으로 마운트한다. CD 잡의 Python 컨테이너에 전용 PVC를 연결한다. |
