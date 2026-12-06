# Calico 네트워크 설정

| 항목 | 내용 |
|---|---|
| 경로 | [calico-installation.yml.j2](../../../../../../srcs/ansible/roles/kubernetes/templates/calico-installation.yml.j2) |
| 시그니처 | `operator.tigera.io/v1`의 `Installation` 템플릿 |
| 파라미터 | `calico_live_pool`, `calico_desired_pool` |
| 호출 | `calico.yml`에서 렌더링해 Kubernetes API에 적용 |
| 기능 | 기존 기본 IPv4 풀의 Operator 기본값을 보존하고 지정한 CIDR·VXLAN 설정을 합친다. 노드 주소는 InternalIP를 사용한다. |
