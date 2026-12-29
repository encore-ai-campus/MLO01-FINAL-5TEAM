# Spark Operator 이미지 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_operator_ci.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_operator_ci.py) |
| 시그니처 | `class OperatorCI(unittest.TestCase)` · `def OperatorCI.setUp(self)` · `def OperatorCI.test_change_selection(self)` · `def OperatorCI.test_manual_and_failed_checks(self)` · `def OperatorCI.test_no_auto_activation_or_override(self)` · `def OperatorCI.test_bad_receipt_and_drift(self)` · `def OperatorCI.test_collect_pinned_review_only(self)` · `def OperatorCI.collect_operator(self)` · `def OperatorCI.test_reused_spark_collects_without_a_new_digest(self)` · `def OperatorCI.test_reused_spark_and_new_web_keep_independent_receipts(self)` · `def OperatorCI.test_new_spark_still_needs_its_own_digest(self)` · `def OperatorCI.test_reused_spark_rejects_wrong_role_commit_digest_and_duplicate(self)` |
| 파라미터 | 임시 명세, 변경 경로, 모의 게시 결과 |
| 호출 | 통합 CI 단위 테스트에서 실행한다. `ci.assign_images`, `ci.collect_receipts`, `operator_ci.main`을 임시 디렉터리에서 대조한다. |
| 기능 | 검사 대상 선택, 설정 변경 차단, 커밋과 digest 불일치 거부, 기존 배포 후보 보존을 확인한다. Spark 단독 재사용과 웹 신규 게시가 섞인 경우를 검증한다. 신규 digest 누락, 잘못된 역할·커밋·digest 및 중복 기록을 거부하는지 검사한다. |
