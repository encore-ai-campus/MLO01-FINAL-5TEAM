# kubernetes/ci-cd/argocd/live_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [live_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/live_guard.py) |
| 시그니처 | `def pod_cursor(report, pod)` · `def check_progress(report, ends)` · `def live_run()` · `def active_contract(doc)` · `def retained_evidence(proof, image)` · `def frozen_window(receipt)` · `def handoff_args(ends, transcript=None)` · `def frozen_positions(ends)` · `def cursor(report, ip)` · `def activation(items, proof, revision)` · `def snapshot(cd, probe)` · `def verify(cd, probe, previous=None)` · `def recovery(cd, probe, folder)` |
| 파라미터 | cd, ends, folder, ip, items, pod, previous, probe, proof, report, revision |
| 호출 | policy_checks, gitops_main, gitops_cutover |
| 기능 | 최초 인계, 단일 판정기 승인, Kafka 저널 및 복구 검증은 CD_LIVE_DECISION_RUN_ID를 사용한다. 재생용 CD_STREAM_RUN_ID로 대체하지 않는다. 최초 인계 위치와 검사 로그를 대조하고 활성화 시 파티션별 정상 전진만 허용한다. Kafka 소유자는 단일 Ready 파드의 podIP 또는 hostIP로 확인한다. 파드와 저널 소유자, 실행 ID 및 처리 위치를 배포와 복구 전후에 검사한다. |
