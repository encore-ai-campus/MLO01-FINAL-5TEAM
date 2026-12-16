# Kubernetes 클러스터 배포

| 항목 | 내용 |
|---|---|
| 경로 | [kubernetes.yml](../../../../srcs/ansible/playbooks/kubernetes.yml) |
| 시그니처 | 플레이북 `kubernetes.yml` |
| 파라미터 | `controlplane`, `workers` 인벤토리 그룹 |
| 호출 | 역할 `kubernetes`의 `validate`, `inspect`, `prepare`, `controlplane`, `calico`, `workers`, `verify` 태스크 |
| 기능 | 노드를 준비하고 컨트롤 플레인 초기화, 네트워크 설치, 워커 가입과 준비 상태 점검을 순서대로 실행한다. |
