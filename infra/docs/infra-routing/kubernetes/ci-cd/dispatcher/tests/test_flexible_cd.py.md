# 배포 전 제약과 격리 회귀 시험

| 항목 | 내용 |
|---|---|
| 경로 | [test_flexible_cd.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_flexible_cd.py) |
| 시그니처 | `<module>` · `class Guard(TestCase)` · `def Guard.setUp(self)` · `def Guard.validate(self)` · `def Guard.test_long_suffix_and_owner_chain(self)` · `def Guard.test_wrong_controller_and_namespace(self)` · `def Guard.test_template_exact_key_set(self)` · `def Guard.test_unknown_dispatcher_stops(self)` · `def Guard.test_probe_validation_does_not_exec(self)` · `def Guard.test_reviewed_upgrade_rejects_unrelated_code_changes(self)` · `def Guard.test_configmap_chunks(self)` · `def failure(code)` · `class Release(TestCase)` · `def Release.test_retry_only_transport(self)` · `def Release.test_protocol_transport_recovers_once(self)` · `def Release.test_no_retry_for_probe_denial(self)` · `def Release.test_isolated_probe_failure(self)` · `def Release.test_prior_success_does_not_approve_new_pair(self)` · `def Release.test_redacted_reason(self)` |
| 파라미터 | code, self |
| 호출 | probe_policy.owned_pod, rollout.validate_probe, gitops_main.select_ready, recovery_review.review |
| 기능 | 파드 소유 관계, 허용 필드, 검사 파일 변경, 전송 재시도, 서비스별 차단과 복구 승인 분리를 오프라인에서 확인한다. |
