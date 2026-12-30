# 빌드 디스크 정리 작업 템플릿

| 항목 | 내용 |
|---|---|
| 경로 | [worker.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/worker.yaml) |
| 시그니처 | CronJob/jenkins-cleanup-template |
| 파라미터 | batch/v1, ci-cd, schedule=0 2 * * *, backoffLimit=0, prune, PROTECTED_DIGESTS, requests.cpu=50m, requests.memory=64Mi, limits.cpu=500m, limits.memory=256Mi, engine, requests.cpu=100m, requests.memory=256Mi, limits.cpu=1, limits.memory=2Gi |
| 호출 | python:3.12-alpine, docker:29-dind, team5-jenkins-build, jenkins-cleanup-scripts, jenkins-cleanup-hub-read |
| 기능 | 정지된 템플릿으로만 사용한다. 정리 파드는 같은 노드의 빌드와 동시에 배치되지 않는다. |
