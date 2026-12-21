# 복구 SSH와 권한 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_recovery_ssh.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery_ssh.py) |
| 시그니처 | `def Restricted.test_only_recovery_uses_restricted_login.fail(*args)` · `class Restricted(unittest.TestCase)` · `def Restricted.setUp(self)` · `def Restricted.get(self, *args)` · `def Restricted.send(self, *args)` · `def Restricted.test_real_client_through_forced_command_twice(self)` · `def Restricted.test_real_client_through_forced_command_twice.kube(*args, body=...)` · `def Restricted.test_real_client_through_forced_command_twice.remote(*args)` · `def Restricted.test_real_client_through_forced_command_twice.transport(cmd, **opts)` · `def Restricted.test_restore_from_history_only(self)` · `def Restricted.test_reject_wrong_source_owner_and_digest(self)` · `def Restricted.test_no_generic_command_or_untrusted_input(self)` · `def Restricted.test_lock_patch_exact_and_scoped(self)` · `def Restricted.test_only_recovery_uses_restricted_login(self)` · `def Restricted.test_rbac_scope_and_admission_binding(self)` |
| 파라미터 | args, body, cmd, opts |
| 호출 | recovery_ssh.dispatch, rollout.remote, configmap_recovery.preflight, release_lock.change_owners, unittest.mock.patch, yaml.safe_load_all, shlex.join |
| 기능 | 모의 SSH에서 명령 제한, 이력과 잠금 검증, 전용 계정 범위와 권한 구성을 확인한다. 실제 클러스터에 연결하지 않는다. |
