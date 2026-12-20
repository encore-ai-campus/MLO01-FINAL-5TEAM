# gitops_main.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_main.py](../../../../srcs/kubernetes/ci-cd/argocd/gitops_main.py) |
| 시그니처 | `def require(ok, message)` · `def edit(path, service, target, operations, image)` · `def update(root, apps)` · `def git(repo, *args, token=None)` · `def commit(repo, apps, revision)` · `def authorize(plan)` · `def check_app(cd, app, revision, wait=False)` · `def stream(cd, app, revision, image, before=None)` · `def gate(cd, action, image)` · `def prepare(cd, folder, plan, token)` · `def publish(cd, folder, repo, token, apps, plan, checks, revision)` · `def locked()` |
| 파라미터 | action, app, apps, before, cd, checks, folder, image, message, ok, operations, path, plan, repo, revision, root, service, target, token, wait |
| 호출 | pending_cd.verify · discord_approval.verify · policy_checks.enforce · rollout.apply · worker_drain.wait · stream_guard.check · git |
| 기능 | 승인된 후보의 이미지 버전을 GitOps main에 일괄 기록하고 Argo CD 동기화 및 서비스 상태를 확인한다. |
