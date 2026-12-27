# 복구 SSH와 권한 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_recovery_ssh.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery_ssh.py) |
| 시그니처 | `def Restricted.last_sync(self)` · `def Restricted.test_no_history_uses_last_success_not_current_revision(self)` · `def Restricted.test_no_history_confines_manifests_to_proven_names(self)` · `def Restricted.test_failed_or_unproven_operation_cannot_replace_history(self)` · `def Restricted.test_verified_bootstrap_cannot_cross_app_or_repository(self)` · `def Restricted.exercise_client(self)` · `def Restricted.test_only_recovery_uses_restricted_login.fail(*args)` · `class Restricted(unittest.TestCase)` · `def Restricted.setUp(self)` · `def Restricted.get(self, *args)` · `def Restricted.send(self, *args)` · `def Restricted.test_real_client_through_forced_command_twice(self)` · `def Restricted.exercise_client.kube(*args, body=...)` · `def Restricted.exercise_client.remote(*args)` · `def Restricted.exercise_client.transport(cmd, **opts)` · `def Restricted.test_restore_from_history_only(self)` · `def Restricted.test_reject_wrong_source_owner_and_digest(self)` · `def Restricted.test_no_generic_command_or_untrusted_input(self)` · `def Restricted.test_lock_patch_exact_and_scoped(self)` · `def Restricted.test_only_recovery_uses_restricted_login(self)` · `def Restricted.test_rbac_scope_and_admission_binding(self)` |
| 파라미터 | args, body, cmd, opts |
| 호출 | configmap_recovery.recovery_sources, configmap_recovery.resolve, recovery_ssh.dispatch, rollout.remote, configmap_recovery.preflight, release_lock.change_owners, unittest.mock.patch, yaml.safe_load_all, shlex.join |
| 기능 | 이력 부재, 마지막 성공 원본과 현재 비교 커밋의 분리, 신뢰할 수 없는 동기화 차단을 확인한다. 모의 SSH에서 명령 제한, 이력과 잠금 검증, 전용 계정 범위와 권한 구성을 확인한다. 실제 클러스터에 연결하지 않는다. |
