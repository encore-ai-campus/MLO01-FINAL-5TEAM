# 복구 기준 검토 자료

| 항목 | 내용 |
|---|---|
| 경로 | [recovery_review.py](../../../../../srcs/kubernetes/ci-cd/argocd/recovery_review.py) |
| 시그니처 | `<module>` · `def review(plan, root)` |
| 파라미터 | plan, root |
| 호출 | success.read, rollout.require_recovery, pending_cd.digest |
| 기능 | CD 성공 기록에서 배포 대상별 이전 digest와 빌드 번호를 읽고 복구 조합의 등록 여부와 누락 기록을 표시한다. 승인과 PVC 기록은 변경하지 않는다. 이전 digest와 동일한 대상과 복구 조합 검토가 필요한 서비스를 구분한다. |
