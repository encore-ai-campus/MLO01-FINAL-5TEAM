# 워커 가입

| 항목 | 내용 |
|---|---|
| 경로 | [workers.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/workers.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/workers.yml` |
| 파라미터 | `k8s_existing_member`, `k8s_node_name`, `k8s_api_endpoint`, `controlplane` 그룹 |
| 호출 | `kubeadm token create`, `kubeadm join`, `kubeadm token delete` |
| 기능 | 새 워커가 짧은 수명의 토큰과 CA 해시로 가입하도록 하고 사용한 토큰을 회수한다. |
