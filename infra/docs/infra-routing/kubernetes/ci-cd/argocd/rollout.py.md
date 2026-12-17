# 배포 검증과 복구

| 항목 | 내용 |
|---|---|
| 경로 | [rollout.py](../../../../../srcs/kubernetes/ci-cd/argocd/rollout.py) |
| 시그니처 | `infra/srcs/kubernetes/ci-cd/argocd/rollout.py::main(candidate)` |
| 파라미터 | 배포 후보와 복구 허용 커밋 쌍 |
| 호출 | CD 단계에서 배포 전후와 실패 시 호출한다. |
| 기능 | 잠금과 기준 상태를 확인하고 실패한 배포를 역순으로 복구한 뒤 재검사한다. |
