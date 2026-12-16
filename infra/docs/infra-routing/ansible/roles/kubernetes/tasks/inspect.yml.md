# 기존 클러스터 식별

| 항목 | 내용 |
|---|---|
| 경로 | [inspect.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/inspect.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/inspect.yml` |
| 파라미터 | `k8s_node_name`, `ansible_host`, `k8s_version`, `k8s_pod_cidr`, `k8s_service_cidr` |
| 호출 | `stat`, `kubectl config view`, `kubectl get configmap`, `kubectl get node` |
| 기능 | kubeadm·CNI 흔적과 API의 노드 UID·주소를 확인해 새 노드와 기존 클러스터 멤버를 식별한다. |
