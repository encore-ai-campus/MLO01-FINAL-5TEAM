# kubeadm 컨트롤 플레인 초기화

| 항목 | 내용 |
|---|---|
| 경로 | [controlplane.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/controlplane.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/controlplane.yml` |
| 파라미터 | `k8s_existing_member`, `k8s_node_name`, `k8s_api_endpoint`, `k8s_version`, 파드·Service CIDR |
| 호출 | `kubeadm init` |
| 기능 | 새 컨트롤 플레인을 지정된 사설 주소와 containerd CRI 소켓으로 초기화한다. |
