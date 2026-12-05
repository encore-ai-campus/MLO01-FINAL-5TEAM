# Calico 설치

| 항목 | 내용 |
|---|---|
| 경로 | [calico.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/calico.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/calico.yml` |
| 파라미터 | `k8s_pod_cidr`, `/etc/kubernetes/admin.conf` |
| 호출 | `get_url`, `kubectl get`, `kubectl diff`, `kubectl apply`, `kubectl wait`, `calico-installation.yml.j2` |
| 기능 | 고정한 Calico 릴리스 파일을 검증하고 Operator가 소유한 정책 필드를 보존해 적용한다. 기본 IPv4 풀에 VXLAN 설정을 반영한다. |
