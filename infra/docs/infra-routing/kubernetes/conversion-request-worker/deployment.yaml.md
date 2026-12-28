# kubernetes/conversion-request-worker/deployment.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/conversion-request-worker/deployment.yaml) |
| 시그니처 | `Deployment/conversion-request-worker` |
| 파라미터 | `apps/v1` · `default` · `replicas=1` · `worker` · `KAFKA_BOOTSTRAP_SERVERS` · `CONVERSION_API_URL` · `CONVERSION_WORKER_TOPIC` · `CONVERSION_WORKER_FAILED_TOPIC` · `CONVERSION_WORKER_GROUP_ID` · `requests.cpu=100m` · `requests.memory=128Mi` · `containerPort=9108` · `port=metrics` · 종료 유예 90초 |
| 호출 | `seonghyeonjo2/final-project:conversion-worker-258-13c31b88f54f@sha256:de092f88706da7528731f4ac2ab66cf11a396c27c5592f29d6a8fe9a9f86cdd6` · `team5-dockerhub` · `pipeline-config` · `recommendation-token` |
| 기능 | 전용 워커 이미지의 초기 digest를 고정한다. `Deployment/conversion-request-worker`의 클러스터 리소스 구성을 정의한다. 단일 복제본을 Recreate로 교체하며 워커 종료에 시간을 준다. |
