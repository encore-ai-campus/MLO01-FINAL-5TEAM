# 서비스별 성공 이력 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_success.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_success.py) |
| 시그니처 | `def Success.test_compare_ledgers(self)` · `def Success.test_compare_held_and_invalid_records(self)` · `def evidence(plan)` · `class Success(unittest.TestCase)` · `def Success.setUp(self)` · `def Success.test_separate_revisions_and_retained_services(self)` · `def Success.test_all_roles_and_profiles(self)` · `def Success.test_training_only_does_not_advance_controller(self)` · `def Success.test_held_and_suspended_not_deployed(self)` · `def Success.test_manifest_only_uses_actual_digest(self)` · `def Success.test_manifest_only_pinned_legacy_tag(self)` · `def Success.test_incomplete_or_rolled_back_never_promoted(self)` · `def Success.test_wrong_digest_or_commit(self)` · `def Success.test_write_failure_and_stale_build(self)` · `def Success.test_agent_and_job_boundaries(self)` |
| 파라미터 | `plan` · `self` |
| 호출 | ledger.undeployed, detect_changes.plan, ci.reuse_receipts, `dict` · `dict.fromkeys` · `events.append` · `release.WORKLOADS.get` · `Path` · `evidence` · `receipt` · `release.build_plan` · `self.cd.mkdir` · `self.ci.mkdir` · `self.enterContext` · `tempfile.TemporaryDirectory` · `ledger.deployed` · `ledger.published` · `ledger.read` · `ledger.update` · `self.assertEqual` · `self.assertNotIn` · `ci.items` · `self.assertNotEqual` · `set` · `ledger.receipt` · `image.split` · `self.assertRaises` · `patch.object` · `path.read_bytes` · `path.read_text` · `path.write_text` · `cd.index` · `ci.index` · `len` · `list` · `self.assertFalse` · `self.assertLess` · `yaml.safe_load` · `yaml.safe_load_all` |
| 기능 | CI·CD 간 누락, 이전 커밋 재검사, 복구 결과와 제외 대상 및 손상 기록을 확인한다. CI와 CD 기록 분리, 설정만 배포한 경우, 부분 실패와 복구, 손상된 기록 보존을 로컬에서 시험한다. |
