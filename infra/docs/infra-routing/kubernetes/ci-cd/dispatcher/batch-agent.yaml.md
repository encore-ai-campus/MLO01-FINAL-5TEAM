# 일괄 이미지 검사 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [batch-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/batch-agent.yaml) |
| 시그니처 | Pod |
| 파라미터 | jenkins-agent, docker-data, /var/lib/docker, team5-jenkins-build PVC |
| 호출 | jenkins/inbound-agent:jdk21, docker:29-dind, dockerd |
| 기능 | 같은 노드에 다른 일괄 빌드 또는 야간 정리 파드가 있으면 배치를 기다린다. 전용 디스크 표식 확인 후 Docker를 시작하고 여러 그룹의 검증 이미지를 k8s-04의 전용 PVC에 유지한다. |
