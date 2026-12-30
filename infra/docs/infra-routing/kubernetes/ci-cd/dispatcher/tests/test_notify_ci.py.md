# CI 알림 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_notify_ci.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_notify_ci.py) |
| 시그니처 | `class NoticeTests(unittest.TestCase)` · `def NoticeTests.setUp(self)` · `def NoticeTests.test_partial_publication(self)` · `def NoticeTests.test_aborted_before_plan(self)` · `def NoticeTests.test_limit_mentions_and_full_sha(self)` · `def NoticeTests.test_wrong_plan(self)` · `def NoticeTests.test_endpoint_and_error(self, connection)` · `def NoticeTests.test_real_plan_and_checked_tags(self)` · `def NoticeTests.test_checks_only_and_post_boundaries(self)` · `def NoticeTests.test_missing_empty_jenkins_variables(self)` · `def NoticeTests.test_failed_test_before_publication(self, lookup)` · `def NoticeTests.test_entrypoint_redacts_failure(self)` · `def NoticeTests.test_failed_test_mentions_only_contact_and_mapped_author(self, lookup)` · `def NoticeTests.test_no_mentions_for_success_or_non_test_failure(self, lookup)` · `def NoticeTests.test_merge_lookup_checks_dev_exact_sha_and_unique_pr(self, connection)` |
| 파라미터 | 가상 계획과 모의 HTTPS 연결 |
| 호출 | dispatcher 단위 검사에서 실행한다. |
| 기능 | 게시 전 빈 환경변수 처리, 게시 중 실패와 계획 생성 전 중단, 멘션 제한, 잘못된 주소와 응답, 실제 CI 계획과 태그 일치, 자격 증명 노출 방지를 검사한다. 검사 실패 멘션과 정확한 dev 병합 PR 식별도 확인한다. |
