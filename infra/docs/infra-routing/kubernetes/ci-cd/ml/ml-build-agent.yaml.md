# ML 단독 빌드 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [ml-build-agent.yaml](../../../../../srcs/kubernetes/ci-cd/ml/ml-build-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | kubernetes.io/hostname In [k8s-01, k8s-03, k8s-04], serviceAccountName=jenkins-agent, jnlp, python, docker, docker.requests.ephemeral-storage=10Gi, docker.limits.ephemeral-storage=14Gi, docker-data.emptyDir.sizeLimit=12Gi |
| 호출 | jenkins/inbound-agent:jdk21, python:3.12-bookworm, docker:29-dind, dockerd |
| 기능 | ML 등 단일 이미지 빌드에서 /var/lib/docker에 임시 볼륨을 연결한다. Jenkins 저장소가 있는 k8s-02를 제외하고 CPU 1500m, 메모리 1792Mi, 임시 저장소 10Gi를 예약할 수 있는 워커를 선택한다. 여러 그룹을 함께 검사할 때는 dispatcher/batch-agent.yaml을 사용한다. |
