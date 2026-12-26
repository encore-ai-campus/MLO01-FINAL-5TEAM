# GitOps 설정 검토 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_config_review.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_config_review.py) |
| 시그니처 | `class ConfigReview(unittest.TestCase)` · `def ConfigReview.setUp(self)` · `def ConfigReview.save(self, branch)` · `def ConfigReview.test_approval(self)` · `def ConfigReview.test_stale(self)` · `def ConfigReview.save_main_ref(self)` · `def ConfigReview.test_rejected_sources(self)` · `def ConfigReview.test_protected(self)` · `def ConfigReview.test_resource_and_image(self)` · `def ConfigReview.test_job_approval_before_write(self)` |
| 파라미터 | `self` · `branch` |
| 호출 | `(ARGO / 'config-review/Jenkinsfile').read_text` · `(self.repo / 'migration').mkdir` · `(self.repo / 'migration/README.md').write_text` · `(self.repo / 'other.yaml').write_text` · `(self.root / 'config-approved.json').exists` · `(self.root / 'discord-approval.json').write_text` · `Path` · `dict` · `job.index` · `json.dumps` · `list` · `patch.object` · `review.approval.load_request` · `review.git` · `review.protected` · `review.record` · `review.review` · `self.addCleanup` · `self.app.mkdir` · `self.assertEqual` · `self.assertFalse` · `self.assertLess` · `self.assertNotEqual` · `self.assertNotIn` · `self.assertRaises` · `self.assertRaisesRegex` · `self.assertTrue` · `self.k.read_text` · `self.k.read_text().replace` · `self.k.write_text` · `self.resource.read_text` · `self.resource.read_text().replace` · `self.resource.read_text().split` · `self.resource.write_text` · `self.save` · `self.save_main_ref` · `str` · `tempfile.TemporaryDirectory` |
| 기능 | 시간대가 있는 모의 승인 기록으로 설정 검토의 승인자 및 채널 검사를 수행한다. 격리된 임시 Git 저장소로 거절, 만료, 변경, 승인, 보호 필드와 검토 잡 권한을 확인한다. |
