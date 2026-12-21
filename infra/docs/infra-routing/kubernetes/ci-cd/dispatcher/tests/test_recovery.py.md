# 성공 버전 선택 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_recovery.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery.py) |
| 시그니처 | `class Recovery(unittest.TestCase)` · `def Recovery.setUpClass(cls)` · `def Recovery.setUpClass.git(*args)` · `def Recovery.setUp(self)` · `def Recovery.request(self, target=...)` · `def Recovery.test_source_pinned_no_ledger_write(self)` · `def Recovery.test_only_selected_image_from_cd_even_when_ci_advanced(self)` · `def Recovery.test_all_active_targets(self)` · `def Recovery.test_holds_and_missing_feedback(self)` · `def Recovery.test_tampering_disabled_stale(self)` · `def Recovery.test_wrong_volume_target_or_role(self)` · `def Recovery.test_rebuild_job_has_no_publishing_or_cd(self)` |
| 파라미터 | `cls` · `args` · `self` · `target` |
| 호출 | `Path` · `cls.addClassCleanup` · `git` · `tempfile.TemporaryDirectory` · `subprocess.check_output` · `patch.dict` · `patch.object` · `receipt` · `self.cd.mkdir` · `self.ci.mkdir` · `self.enterContext` · `success.published` · `success.update` · `recovery.candidate` · `archive.extractfile` · `recovery.rebuild` · `self.assertEqual` · `tarfile.open` · `evidence` · `list` · `release.build_plan` · `release.preview` · `self.assertIn` · `self.assertRaises` · `self.request` · `success.deployed` · `self.subTest` · `success.read` · `dict` · `self.assertNotIn` · `self.assertTrue` · `yaml.safe_load` |
| 기능 | 재빌드 잡에 Argo CD 자격 증명 참조가 없는지 확인한다. 임시 Git과 성공 기록으로 단일 대상 선택, 잘못된 요청 거부, 변경된 기록과 검증 결과를 검사한다. |
