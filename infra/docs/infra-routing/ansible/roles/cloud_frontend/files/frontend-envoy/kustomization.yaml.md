# kustomization.yaml

<!-- routing-signature: variables -->

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml](../../../../../../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `kustomize.config.k8s.io/v1beta1` |
| 호출 | `deployment.yaml`, `envoy.yaml` |
| 기능 | 독립 Envoy 설정을 해시가 붙은 ConfigMap으로 생성한다. |
