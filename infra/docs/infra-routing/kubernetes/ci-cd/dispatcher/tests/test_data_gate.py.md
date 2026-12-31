# kubernetes/ci-cd/dispatcher/tests/test_data_gate.py

| 항목 | 내용 |
|---|---|
| 경로 | [tests/test_data_gate.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_data_gate.py) |
| 시그니처 | `def CommitGateTests.test_missing_historical_runner_stops_before_tests(self)` · `class CommitGateTests(unittest.TestCase)` · `def CommitGateTests.setUp(self)` · `def CommitGateTests.report(self, revisions, failed=...)` · `def CommitGateTests.test_mixed_failure_then_head_retry(self)` · `def CommitGateTests.test_complete_batch_and_bad_reports(self)` · `def CommitGateTests.test_no_checkpoint_on_command_error_or_missing_log(self)` · `def CommitGateTests.test_missing_base_and_stale_writer(self)` · `def CommitGateTests.test_real_gate_on_private_history(self)` · `def CommitGateTests.git(self, *args)` · `def CommitGateTests.fixture(self, outcome)` · `def CommitGateTests.test_jenkins_archives_before_writing_and_blocking(self)` |
| 파라미터 | `self` · `revisions` · `failed` · `args` · `outcome` |
| 호출 | `data_gate.check` · `data_gate.save` · `data_gate.validate` · `ci_commit_gate.py` · `tempfile.TemporaryDirectory` |
| 기능 | 독립 임시 Git 이력과 합성 테스트를 이용해 기존 offline 종료 문구가 있는 실패 묶음과 복구 SHA 재검사, 잘못된 종료 문구 거부, 기록 누락, 오래된 기록 거부, Jenkins 처리 순서를 검증한다. |
