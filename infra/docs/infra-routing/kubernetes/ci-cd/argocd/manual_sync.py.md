# manual_sync.py

| 항목 | 내용 |
|---|---|
| 경로 | [manual_sync.py](../../../../../srcs/kubernetes/ci-cd/argocd/manual_sync.py) |
| 시그니처 | `<module>` · `def targets(record)` · `def remaining(record, verified)` · `def evidence(target, row, revision)` · `def inspect_one(target, row, context)` · `def inventory(record, context)` · `def record_verified(cd_root, record, result, build)` · `def confirm(ci_root, cd_root, record, result, build)` · `def reconcile(ci_root, cd_root, mode, build, refs)` |
| 파라미터 | refs, mode, build, ci_root, cd_root, record, result |
| 호출 | pending.validate, baseline.verify, policy_checks.streaming, success.update |
| 기능 | 사전 검사 실패 후보에 한해 CI와 GitOps, 실제 배포 증거가 일치하는 서비스의 목록을 만든다. 검토값이 맞으면 이전 후보를 보관하고 CD 기록을 갱신한다. 증거가 부족한 대상은 남긴다. |
