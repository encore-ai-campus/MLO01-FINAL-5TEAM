# 외부 실행 코드 검사 회귀 테스트

| 항목 | 내용 |
|---|---|
| 경로 | [test_runtime_code.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_runtime_code.py) |
| 시그니처 | `def RuntimeCode.reviewed_fixture(self)` · `def RuntimeCode.test_legacy_needs_review_and_native_keeps_watcher(self)` · `def RuntimeCode.test_rollback_requires_original_code_even_after_unmount(self)` · `def deployment(dep)` · `def config(dep)` · `class RuntimeCode(unittest.TestCase)` · `def RuntimeCode.setUp(self)` · `def RuntimeCode.test_mapping_and_sources(self)` · `def RuntimeCode.test_bad_mount(self)` · `def RuntimeCode.test_shadowed_and_shared(self)` · `def RuntimeCode.test_strict_content_inventory(self)` · `def RuntimeCode.test_content_matches_trusted_source_only(self)` · `def RuntimeCode.test_watcher_pair_and_consumer_are_checked_together(self)` · `def RuntimeCode.test_watcher_reference_cannot_be_learned_from_live_data(self)` · `def RuntimeCode.test_watcher_rechecked_after_promotion(self)` · `def RuntimeCode.test_release_and_recheck(self)` · `def RuntimeCode.test_cutover_needs_evidence_and_actual_mounts(self)` · `def RuntimeCode.test_unrelated_app_does_not_read_code(self)` |
| 파라미터 | `dep` · `self` |
| 호출 | `code.redis_mode` · `code.legacy_digest` · `self.reviewed_fixture` · `ast.parse` · `patch.dict` · `deployment` · `config` · `code.check_mount` · `code.bindings` · `code.snapshot` · `code.verify` · `refs.requirements` · `refs.guard` · `cutover.check_runtime_inputs` · `code.live_check` |
| 기능 | 기존 승인 누락, 이미지 전환 후 감시기 보존, 복구 전후 코드 변조를 시험한다. Redis 복구 감시기 두 파일이 일치하더라도 컨슈머가 다르면 차단하고, 고정 해시 누락·원본 변경·재검사 중 파일 삭제를 감지하는지 확인한다. 로컬 파일과 가짜 ConfigMap으로 마운트 누락·우회, 승인 기준 누락, 실행 코드 차이, 배포 후 변경 및 무관한 앱의 조회 생략을 검사한다. |
