# Ubuntu 노드 공통 준비

| 항목 | 내용 |
|---|---|
| 경로 | [prepare.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/prepare.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/prepare.yml` |
| 파라미터 | `k8s_version`, `k8s_existing_member`, `ansible_host`, `controlplane` 그룹 |
| 호출 | APT, `swapoff`, `modprobe`, `sysctl`, `containerd.toml.j2`, `crictl info`, `docker.yml` |
| 기능 | swap을 비활성화하고 containerd와 Kubernetes 패키지를 준비한다. 컨트롤 플레인에서 Docker 설치를 호출한다. |
