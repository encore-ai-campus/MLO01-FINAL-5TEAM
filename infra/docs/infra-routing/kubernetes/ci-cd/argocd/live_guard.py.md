# kubernetes/ci-cd/argocd/live_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [live_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/live_guard.py) |
| 시그니처 | `def cursor(report, ip)` · `def activation(items, proof, revision)` · `def snapshot(cd, probe)` · `def verify(cd, probe, previous=None)` · `def recovery(cd, probe, folder)` |
| 파라미터 | cd, folder, ip, items, previous, probe, proof, report, revision |
| 호출 | policy_checks, gitops_main, gitops_cutover |
| 기능 | 파드와 저널 소유자, 실행 ID 및 처리 위치를 배포와 복구 전후에 검사한다. |
