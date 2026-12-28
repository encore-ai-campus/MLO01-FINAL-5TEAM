# kubernetes/ci-cd/dispatcher/tests/test_harness_selection.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_harness_selection.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_harness_selection.py) |
| 시그니처 | `class HarnessSelection(unittest.TestCase)` · `def HarnessSelection.test_tools_only(self)` · `def HarnessSelection.test_service_change_keeps_its_targets(self)` · `def HarnessSelection.test_unknown_still_blocks_publication(self)` · `def HarnessSelection.test_invalid_ruff_config(self)` |
| 파라미터 | `self` · `TOOLS` · `RULES` |
| 호출 | `detect_changes.load_rules` · `detect_changes.plan` · `checks.validate_files` · `tempfile.TemporaryDirectory` |
| 기능 | 도구 설정만 변경한 경우와 서비스 소스를 함께 변경한 경우를 구분한다. 미등록 경로의 게시 차단과 잘못된 Ruff 설정 거부를 검증한다. |
