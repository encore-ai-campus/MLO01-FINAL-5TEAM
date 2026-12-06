# Kubernetes 기본 버전과 네트워크 대역

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/kubernetes/defaults/main.yml) |
| 시그니처 | 역할 `kubernetes`의 기본 변수 |
| 파라미터 | `k8s_version`, `k8s_pod_cidr`, `k8s_service_cidr`, `k8s_reserved_cidrs` |
| 호출 | 클러스터 검증·설치와 Calico 템플릿에서 참조 |
| 기능 | Kubernetes 패치 버전과 파드·Service CIDR, 중복 검사에 추가할 원격 대역을 지정한다. |
