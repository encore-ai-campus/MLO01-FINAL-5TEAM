# 워커 파드 CPU·메모리 수집

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/prometheus/components.yaml) |
| 시그니처 | `kube-system/prometheus` Deployment·Service·ServiceAccount, ConfigMap, PVC, 조회용 RBAC |
| 파라미터 | 파드 1개, CPU 250m, 메모리 512Mi, PVC 5Gi, 수집 주기 15초 |
| 호출 | `worker-resource`는 각 kubelet의 HTTPS `/metrics/resource`를, `worker-process`는 [Process Exporter](../process-exporter/components.yaml.md) 파드의 `/metrics`를 읽는다. |
| 기능 | 파드별 사용량과 워커별 프로세스 그룹의 CPU·RSS·개수 이력을 보관하고 내부 Service의 9090 포트로 조회를 제공한다. |
