# kubernetes/ci-cd/dispatcher/tests/test_live_cd.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_live_cd.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_live_cd.py) |
| 시그니처 | `def test_active_writer_approval_is_independent_of_replay(self)` · `def test_pending_settings_pin_both_identities(self)` · `def test_retained_handoff(self)` · `def setUp(self)` · `def scope(self, *files, carry=None, full=False)` · `def test_scope(self)` · `def plan(self, enabled=True)` · `def test_promotion_and_receipts(self)` · `def test_scope_tampering(self)` · `def test_reject_omission(self)` · `def test_gitops_patch(self)` · `def test_cursor_and_rollback(self)` · `def test_ready_single_writer_and_protected_jobs(self)` · `def test_read_only_journal(self)` · `def test_partial_cd_retains_only_unapplied_targets(self)` |
| 파라미터 | enabled, self |
| 호출 | unittest → LiveCD |
| 기능 | 판정기 1대에서 재생 ID 변경은 허용하고 판정기 ID 변경·누락은 차단한다. 두 ID의 대기 후보 보호를 검사한다. 보존 구간 인계와 경계 불일치를 시험한다. 판정기 범위, 후보 변조, 부분 성공, GitOps 변경 및 복구 차단을 오프라인 검사한다. |
