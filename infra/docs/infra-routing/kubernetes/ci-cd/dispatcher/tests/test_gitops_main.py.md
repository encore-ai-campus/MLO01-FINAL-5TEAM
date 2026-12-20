# test_gitops_main.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_gitops_main.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops_main.py) |
| 시그니처 | `def setUp(self)` · `def test_git_commit_is_idempotent(self)` · `def test_unauthorized_or_stale(self)` · `def test_advanced_dev_defers_before_gitops_access(self)` · `def test_template_and_sidecars(self)` · `def test_live_app_requires_exact_gitops_source(self)` · `def attempt(self, *, moved=False, failed=False, busy=False, wait=False)` · `def test_lock_busy(self)` · `def test_wait_under_lock(self)` · `def test_main_advanced(self)` · `def test_failed_sync_retains_lock(self)` · `def test_confirmed(self)` · `def fake_git(repo, *args, **kwargs)` · `def check(client, name, rev, wait=False)` · `def locked()` |
| 파라미터 | client, name, repo, rev, self, wait |
| 호출 | gitops_main.prepare · gitops_main.publish · gitops_main.commit · rollout.apply |
| 기능 | 임시 저장소와 모의 응답으로 승인·대기·잠금·이미지 변경·원격 충돌·실패 처리를 검증한다. |
