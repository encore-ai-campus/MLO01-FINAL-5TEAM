# kubernetes/conversion-request-worker/deployment.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/conversion-request-worker/deployment.yaml) |
| 시그니처 | `Deployment/conversion-request-worker` |
| 파라미터 | `apps/v1` · `default` · `replicas=1` · `worker` · `KAFKA_BOOTSTRAP_SERVERS` · `CONVERSION_API_URL` · `CONVERSION_WORKER_TOPIC` · `CONVERSION_WORKER_FAILED_TOPIC` · `CONVERSION_WORKER_GROUP_ID` · `requests.cpu=100m` · `requests.memory=128Mi` · `containerPort=9108` · `port=metrics` · 종료 유예 90초 |
| 호출 | `seonghyeonjo2/final-project:api-sha-ab54bdf@sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2` · `team5-dockerhub` · `pipeline-config` · `recommendation-token` |
| 기능 | `Deployment/conversion-request-worker`의 클러스터 리소스 구성을 정의한다. 단일 복제본을 Recreate로 교체하며 워커 종료에 시간을 준다. |
