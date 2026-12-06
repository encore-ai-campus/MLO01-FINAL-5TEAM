# 노드 Ready와 워커 할당량 확인

| 항목 | 내용 |
|---|---|
| 경로 | [verify.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/verify.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/verify.yml` |
| 파라미터 | `controlplane`, `workers`, `k8s_node_name`, `ansible_host` |
| 호출 | `kubectl rollout status`, `kubectl wait`, `kubectl get nodes -o json`, `debug` |
| 기능 | Calico와 CoreDNS를 기다리고 노드별 IP·역할·containerd 사용 여부와 워커의 스케줄 가능 상태, 할당 가능 CPU·메모리를 확인한다. |
