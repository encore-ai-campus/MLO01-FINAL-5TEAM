# 외부 참조 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_external_refs.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_external_refs.py) |
| 시그니처 | `class JobReferences(unittest.TestCase)` · `def JobReferences.lookup(self, verb, kind, name, *args)` · `def JobReferences.check(self, image)` · `def JobReferences.setUp(self)` · `def JobReferences.test_promotion_and_legacy_recovery(self)` · `def JobReferences.test_missing_resources(self)` · `def JobReferences.test_wrong_template(self)` · `def JobReferences.test_pending_evidence(self)` · `def JobReferences.test_settings(self)` · `def JobReferences.test_evidence_scope(self)` · `def pod(**extra)` · `def collect(*docs)` · `class References(unittest.TestCase)` · `def References.test_nested(self)` · `def References.test_projected_and_subpath(self)` · `def References.test_unknown_and_wrong_key(self)` · `def References.test_managed(self)` · `def References.test_optional_cannot_hide_required(self)` · `def References.test_remote_only_key_names(self)` · `def References.test_namespace_and_secret_doc(self)` |
| 파라미터 | verb · kind · name · args · image · `self` |
| 호출 | pending_cd.settings · subprocess.check_output · `Mock` · `RuntimeError` · `collect` · `dict` · `len` · `lookup.assert_called_once` · `lookup.reset_mock` · `patch.object` · `pod` · `refs.guard` · `refs.requirements` · `refs.verify` · `self.assertEqual` · `self.assertIn` · `self.assertNotIn` · `self.assertRaises` · `set` · `str` · `yaml.safe_dump` |
| 기능 | 재생·일 배치 실행 증빙, 리소스 누락, 이전 이미지 복구, 대기 후보 재검사를 모의 검증한다. 선택 참조, 키 누락, 템플릿, 볼륨, 조회 오류를 모의 검증한다. |
