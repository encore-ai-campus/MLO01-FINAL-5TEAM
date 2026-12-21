# 일괄 이미지 검사 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [batch-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/batch-agent.yaml) |
| 시그니처 | Pod |
| 파라미터 | jenkins-agent, docker-data, /var/lib/docker, 32Gi |
| 호출 | jenkins/inbound-agent:jdk21, docker:29-dind, dockerd |
| 기능 | 여러 그룹에서 검증한 이미지를 게시까지 한 파드의 emptyDir에 보존한다. |
