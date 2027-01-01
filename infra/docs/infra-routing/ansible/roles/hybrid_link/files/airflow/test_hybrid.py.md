# test_hybrid.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/test_hybrid.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/test_hybrid.py) |
| 시그니처 | `<module>`, `class HybridTests(unittest.TestCase)`, `def HybridTests.setUp(self)`, `def HybridTests.test_default_local_hybrid_and_failure_never_call_both(self)`, `def HybridTests.test_default_local_hybrid_and_failure_never_call_both.train(context, selected, retriever)`, `def HybridTests.test_missing_policy_never_trains_locally(self)`, `def HybridTests.test_missing_policy_never_trains_locally.train(context, selected, retriever)`, `def HybridTests.test_corrupt_truncated_and_misplaced_data(self)`, `def HybridTests.test_scope_and_cross_model_metadata(self)`, `def HybridTests.test_no_wrong_task_or_mismatched_result(self)` |
| 파라미터 | `self`, `context`, `selected`, `retriever` |
| 호출 | `routing.route`, `transfer.send`, `transfer.receive`, `inputs.input_paths`, `transfer.identity`, `dispatch.restore` |
| 기능 | AWS 접속 없이 실행 위치 선택, 경로 범위, 전송 오류와 결과 식별자 검사를 검증한다. |
