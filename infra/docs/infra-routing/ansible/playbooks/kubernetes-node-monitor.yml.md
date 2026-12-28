# On-Premises Kubernetes 노드 장애 감지

| 항목 | 내용 |
|---|---|
| 경로 | [kubernetes-node-monitor.yml](../../../../srcs/ansible/playbooks/kubernetes-node-monitor.yml) |
| 시그니처 | 플레이북 `kubernetes-node-monitor.yml` |
| 파라미터 | `onprem`, `controlplane`, `workers` 인벤토리 그룹 |
| 호출 | `systemd_service`, `kubectl get --raw`, `kubectl wait`, `kubectl get pod` |
| 기능 | kubelet heartbeat 및 HTTP/2를 한 노드씩 갱신한 뒤 컨트롤 플레인 장애 판단 기준을 적용하고 실제 설정을 확인합니다. |

<!-- routing-signature: play/Configure On-Premises kubelet heartbeats -->
<!-- routing-signature: ansible.builtin.assert/Require the full cluster for this rollout -->
<!-- routing-signature: ansible.builtin.slurp/Read the existing kubelet configuration -->
<!-- routing-signature: ansible.builtin.copy/Configure the Lease duration and node status update interval -->
<!-- routing-signature: ansible.builtin.file/Ensure the local kubelet drop-in directory exists -->
<!-- routing-signature: ansible.builtin.copy/Set the kubelet HTTP/2 timeouts -->
<!-- routing-signature: ansible.builtin.systemd_service/Restart kubelet when its settings changed -->
<!-- routing-signature: ansible.builtin.command/Verify the effective kubelet heartbeat settings -->
<!-- routing-signature: ansible.builtin.command/Wait for this node to report Ready -->
<!-- routing-signature: play/Configure On-Premises controller manager node monitoring -->
<!-- routing-signature: ansible.builtin.slurp/Read the controller manager static Pod manifest -->
<!-- routing-signature: ansible.builtin.copy/Keep the first rollback copy outside the static Pod directory -->
<!-- routing-signature: ansible.builtin.copy/Set the node grace period and monitor interval -->
<!-- routing-signature: ansible.builtin.command/Wait for the controller manager to report Ready with both flags -->
