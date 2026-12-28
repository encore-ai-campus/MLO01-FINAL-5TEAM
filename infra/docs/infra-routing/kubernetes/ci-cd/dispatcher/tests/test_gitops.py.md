# GitOps 변경안 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_gitops.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops.py) |
| 시그니처 | `class GitOpsTest(unittest.TestCase)` · `def GitOpsTest.setUp(self)` · `def GitOpsTest.test_candidate_to_patch(self)` · `def GitOpsTest.test_ml_release_and_retry(self)` · `def GitOpsTest.test_reject_partial_or_stale(self)` · `def GitOpsTest.test_layout_guard(self)` |
| 파라미터 | `self` |
| 호출 | `(release.K8S / 'airflow/worker-release.yaml').read_text` · `(release.K8S / 'frontend/deployment.yaml').read_text` · `diff.count` · `diff.encode` · `gitops.git` · `gitops.git('rev-parse', 'HEAD').strip` · `gitops.preview` · `gitops.render` · `patch.object` · `receipt` · `release.updates` · `self.assertEqual` · `self.assertIn` · `self.assertNotIn` · `self.assertRaises` · `source.replace` · `subprocess.run` · `yaml.safe_load` |
| 기능 | API와 워커에 다른 digest를 적용한다. 이미지와 소스 커밋 변경, 중복 실행, 후보와 컨테이너 검증 실패, 패치 적용 가능성을 확인한다. |
