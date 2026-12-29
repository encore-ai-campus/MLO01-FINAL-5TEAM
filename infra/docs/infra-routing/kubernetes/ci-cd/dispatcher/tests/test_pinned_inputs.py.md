# kubernetes/ci-cd/dispatcher/tests/test_pinned_inputs.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_pinned_inputs.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_pinned_inputs.py) |
| 시그니처 | `class PinnedInputs(unittest.TestCase)` · `def PinnedInputs.test_template_rejects_other_source(self)` · `def PinnedInputs.test_artifacts_bound_to_plan(self)` · `def PinnedInputs.test_config_policy_respects_state_and_rollback(self)` · `def PinnedInputs.test_unreviewed_gitops_candidate_never_uses_deploy_branch(self)` · `def PinnedInputs.test_mlflow_must_match_rendered_revision(self)` |
| 파라미터 | 임시 디렉터리와 합성 계획 |
| 호출 | config_review.config_mode · config_release.require_recovery · unittest, pinned_inputs |
| 기능 | 현재 허용된 설정과 미전환 서비스의 차단을 검증한다. MLflow는 전환을 가정한 경우에도 복구 근거를 요구한다. 전달한 입력의 변조, 기준 커밋 불일치, 설정 배포 범위 이탈, 복구 조건 누락과 MLflow 이미지 불일치를 검사한다. |
