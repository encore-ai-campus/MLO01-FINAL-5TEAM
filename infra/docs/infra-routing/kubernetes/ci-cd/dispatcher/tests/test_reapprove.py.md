# 기존 CI 성공 후보 재승인 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_reapprove.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_reapprove.py) |
| 시그니처 | `<module>` · `class Reapproval` · `def Reapproval.setUp(self)` · `def Reapproval.test_timer_uses_original_bytes_and_requires_new_approval(self)` · `def Reapproval.test_reject_other_states(self)` · `def Reapproval.test_no_other_scope_change(self)` |
| 파라미터 | `self` · 임시 디렉터리 · 합성 후보 · 모의 dev 커밋 |
| 호출 | retry.prepare · p.take · p.prepare · p.restore_approval |
| 기능 | 기존 후보의 바이트와 서비스별 대상, 새 승인 필요 여부, CI 재빌드 요청 부재를 검사한다. 실패 유형이나 배포 범위가 달라지면 차단되는지 확인한다. |
