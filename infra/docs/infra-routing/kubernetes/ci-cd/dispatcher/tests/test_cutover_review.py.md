# 전환 준비 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_cutover_review.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_cutover_review.py) |
| 시그니처 | `<module>` · `def evidence(name)` · `class Review(unittest.TestCase)` · `def Review.test_only_exact_revisions(self)` · `def Review.test_wrong_receipt(self)` · `def Review.test_cart_waits_for_db_and_drain(self)` · `def Review.test_no_schedule_overwrite(self)` · `def Review.test_mlflow_readback_still_required(self)` · `def Review.test_unrelated_target(self)` |
| 파라미터 | 합성 후보와 로컬 리소스 목록 |
| 호출 | review.review · review.airflow_review · test_mlflow_handover.inventory |
| 기능 | 오래된 후보, DB 대기, 검증 오류와 외부 재생 설정 보존을 확인한다. |
