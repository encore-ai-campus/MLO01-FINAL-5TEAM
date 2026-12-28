# ML 단독 빌드 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [ml-build-agent.yaml](../../../../../srcs/kubernetes/ci-cd/ml/ml-build-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | kubernetes.io/hostname=k8s-01, serviceAccountName=jenkins-agent, jnlp, python, docker, docker.requests.ephemeral-storage=10Gi, docker.limits.ephemeral-storage=14Gi, docker-data.emptyDir.sizeLimit=12Gi |
| 호출 | jenkins/inbound-agent:jdk21, python:3.12-bookworm, docker:29-dind, dockerd |
| 기능 | ML 단독 빌드에서 /var/lib/docker에 임시 볼륨을 연결한다. k8s-01에서 요청량을 확보하지 못하면 대기한다. 여러 그룹을 함께 검사할 때는 dispatcher/batch-agent.yaml을 사용한다. |
