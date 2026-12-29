# kubernetes/ci-cd/dispatcher/tests/test_worker_handover.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_worker_handover.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_worker_handover.py) |
| 시그니처 | `def FirstWorker.setUp(self)` · `def FirstWorker.review(self, app, *data)` · `def FirstWorker.test_changed_worker_check_builds_only_both_images(self)` · `def FirstWorker.test_preview_never_adds_frontend_or_edits_input(self)` · `def FirstWorker.test_reject_changed_receipts_and_shared_target_removal(self)` · `def FirstWorker.test_reject_changed_digest(self)` · `def FirstWorker.test_block_moving_or_unknown_baseline(self)` · `def FirstWorker.test_activation_requires_matching_new_pod_evidence(self)` · `def FirstWorker.test_initial_tags_cannot_enable_automatic_sync(self)` · `def FirstWorker.test_pending_publication_cannot_seed_a_first_replacement(self)` · `def FirstWorker.test_compare_blocks_old_grace_and_enable_without_proof(self)` · `def ImageComparison.test_bundled_file_is_checked_offline_by_id(self)` · `def fixture(app)` · `class FirstWorker(unittest.TestCase)` · `class ImageComparison(unittest.TestCase)` |
| 파라미터 | `app` · `live` · `rendered` · `self` |
| 호출 | `detect_changes.plan` · `worker_review.review` · `cutover.worker_ready` · `cutover.require_match` · `subprocess.run` |
| 기능 | 합성 워커와 가짜 Docker 명령으로 내장 코드 불일치, 잘못된 후보, 설정 충돌과 자동화 전환 차단을 검증한다. |
