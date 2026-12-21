# kubernetes/ci-cd/dispatcher/tests/test_model_http.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_model_http.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_model_http.py) |
| 시그니처 | `class ModelHttpTests(TestCase)` · `def ModelHttpTests.setUp(self)` · `def ModelHttpTests.test_200_requires_the_pinned_model_and_feature_revision(self)` · `def ModelHttpTests.test_successful_refresh_cannot_return_the_previous_ranking(self)` · `def ModelHttpTests.test_corrupt_selection_still_has_valid_outer_checksums(self)` · `def ModelHttpTests.test_conversion_rejects_wrong_probability_or_model_before_accepting_the_db_row(self)` · `def ModelHttpTests.test_dispatcher_requires_http_before_push(self)` |
| 파라미터 | `self` |
| 호출 | `Path` · `SPEC.loader.exec_module` · `importlib.util.module_from_spec` · `importlib.util.spec_from_file_location` · `enumerate` · `json.dumps` · `patch.object` · `probe.check_recommendations` · `self.assertRaises` · `self.subTest` · `self.assertRaisesRegex` · `json.loads` · `probe.mismatched_selection` · `self.assertEqual` · `sha256` · `MagicMock` · `patch.dict` · `probe.check_predictions` · `job.index` · `self.assertIn` · `self.assertLess` |
| 기능 | The model HTTP checks must fail on a plausible but incorrect 200 response. |
