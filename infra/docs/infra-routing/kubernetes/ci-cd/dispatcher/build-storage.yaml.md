# Jenkins 일괄 빌드 전용 로컬 볼륨

| 항목 | 내용 |
|---|---|
| 경로 | [build-storage.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/build-storage.yaml) |
| 시그니처 | `PersistentVolume/team5-jenkins-build` · `PersistentVolumeClaim/team5-jenkins-build` |
| 파라미터 | k8s-04, ci-cd, 50Gi, ReadWriteOnce, Retain, /mnt/jenkins-build/docker-data |
| 호출 | [batch-agent.yaml](batch-agent.yaml.md) |
| 기능 | k8s-04의 별도 60GB 디스크에 배치한 Docker 데이터 디렉터리를 일괄 빌드 전용 PVC와 정적으로 연결한다. |
