# deployment.yaml

<!-- routing-signature: variables -->

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml](../../../../../../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml) |
| 시그니처 | `Deployment/frontend-envoy` |
| 파라미터 | `apps/v1`, `replicas=2`, `envoy`, `requests.cpu=100m`, `requests.memory=128Mi`, `containerPort=8080` |
| 호출 | `envoyproxy/envoy:v1.40.2@sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223`, `frontend-ingress-envoy` |
| 기능 | 두 워커에 프록시를 분산하고 관리 포트와 CSS 응답을 확인한다. |
