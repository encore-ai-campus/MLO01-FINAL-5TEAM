# envoy.yaml

<!-- routing-signature: variables -->

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml](../../../../../../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml) |
| 시그니처 | `admin`, `static_resources` |
| 파라미터 | `address`, `listeners`, `clusters` |
| 호출 | 없음 |
| 기능 | 헤더를 보존하며 프론트 요청 분산, 재시도 및 상태 검사를 수행한다. |
