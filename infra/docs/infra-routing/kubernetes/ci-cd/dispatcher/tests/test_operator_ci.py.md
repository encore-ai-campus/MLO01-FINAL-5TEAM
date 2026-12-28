# Spark Operator 이미지 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_operator_ci.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_operator_ci.py) |
| 시그니처 | `class OperatorCI(unittest.TestCase)` · `def OperatorCI.setUp(self)` · `def OperatorCI.test_change_selection(self)` · `def OperatorCI.test_manual_and_failed_checks(self)` · `def OperatorCI.test_no_auto_activation_or_override(self)` · `def OperatorCI.test_bad_receipt_and_drift(self)` · `def OperatorCI.test_collect_pinned_review_only(self)` |
| 파라미터 | 임시 명세, 변경 경로, 모의 게시 결과 |
| 호출 | 통합 CI 단위 테스트에서 실행한다. |
| 기능 | 검사 대상 선택, 설정 변경 차단, 커밋과 digest 불일치 거부, 기존 배포 후보 보존을 확인한다. |
