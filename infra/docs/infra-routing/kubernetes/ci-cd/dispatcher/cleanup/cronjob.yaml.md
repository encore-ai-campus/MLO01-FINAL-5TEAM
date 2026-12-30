# 오전 2시 빌드 파드 확인

| 항목 | 내용 |
|---|---|
| 경로 | [cronjob.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/cronjob.yaml) |
| 시그니처 | CronJob/jenkins-cleanup-check |
| 파라미터 | batch/v1, ci-cd, schedule=0 2 * * *, backoffLimit=0, serviceAccountName=jenkins-cleanup-check, check, requests.cpu=50m, requests.memory=64Mi, limits.cpu=500m, limits.memory=256Mi |
| 호출 | python:3.12-alpine, jenkins-cleanup-scripts, team5-ci-success, team5-cd-success |
| 기능 | 서울 시간 오전 2시에 확인용 파드만 실행한다. 두 성공 기록은 읽기 전용이다. |
