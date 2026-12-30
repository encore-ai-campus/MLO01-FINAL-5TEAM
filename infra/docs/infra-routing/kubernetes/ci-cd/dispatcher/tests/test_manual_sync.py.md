# test_manual_sync.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_manual_sync.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_manual_sync.py) |
| 시그니처 | `<module>` · `def ReceiptTests.setUp(self)` · `def ReceiptTests.test_input_scope(self)` · `def ReceiptTests.test_wrong_build_or_digest(self)` · `def ReceiptTests.test_partial_preserves_other_work(self)` · `def ReceiptTests.test_review_only(self)` · `def ReceiptTests.test_preview_confirmation_and_archive(self)` · `def ReceiptTests.test_reuse_preserves_source_and_expires_approval(self)` · `def ReceiptTests.test_unverified_changes_and_dags_are_not_reused(self)` · `def ReceiptTests.test_pending_mixed_scope(self)` · `def ReceiptTests.test_redacted_holds(self)` · `def ReceiptTests.test_timer_guards(self)` · `def ReceiptTests.test_only_exact_recovery_pairs(self)` · `def ReceiptTests.test_catchup_only_exact_publication(self)` · `def ReceiptTests.test_independent_invalid_policy(self)` · `def ReceiptTests.test_redis_both_deployments(self)` · `def ReceiptTests.test_recovery_report_binding(self)` |
| 파라미터 | 테스트용 임시 디렉터리와 합성 기록 |
| 호출 | manual.reconcile, pending.recall, pending.verify, main.select_ready |
| 기능 | 게시 기록 재사용, 승인 무효화, 복구 조합, 수동 대조와 일부 보류, Redis 감시기 및 승인 카드 일치 여부를 오프라인에서 검증한다. |
