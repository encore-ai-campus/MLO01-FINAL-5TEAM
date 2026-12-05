# Calico 네트워크 설정

| 항목 | 내용 |
|---|---|
| 경로 | [calico-installation.yml.j2](../../../../../../srcs/ansible/roles/kubernetes/templates/calico-installation.yml.j2) |
| 시그니처 | `operator.tigera.io/v1`의 `Installation` 템플릿 |
| 파라미터 | `k8s_pod_cidr` |
| 호출 | `calico.yml`에서 렌더링해 Kubernetes API에 적용 |
| 기능 | IPv4 파드 풀과 VXLAN을 설정하고 노드 InternalIP를 선택한다. |
