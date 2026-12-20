# gitops_main.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_main.py](../../../../../srcs/kubernetes/ci-cd/argocd/gitops_main.py) |
| 시그니처 | `def require(ok, message)` · `def edit(path, service, target, operations, image)` · `def update(root, apps)` · `def git(repo, *args, token=...)` · `def commit(repo, apps, revision)` · `def authorize(plan)` · `def check_app(cd, app, revision, wait=..., *, recovering_from=...)` · `def stream(cd, app, revision, image, before=...)` · `def gate(cd, action, image, *owner)` · `def check_projection(cd, app, state)` · `def prepare(cd, folder, plan, token)` · `def revert_commit(repo, base, failed)` · `def restore(cd, folder, repo, token, apps, plan, base, revision, prior, identities, ml)` · `def publish(cd, folder, repo, token, apps, plan, checks, revision, *, config_guard=...)` · `def prepare.locked()` · `class Recovered(RuntimeError)` |
| 파라미터 | action, app, apps, args, base, before, cd, checks, failed, folder, identities, image, message, ml, ok, operations, owner, path, plan, prior, recovering_from, repo, revision, root, service, state, target, token, wait |
| 호출 | pending_cd.verify · discord_approval.verify · policy_checks.enforce · rollout.apply · worker_drain.wait · stream_guard.check · git · revert_commit · restore · pending_cd.recovered · rollout.verify · check_projection · cd.kube · policy_checks.stream_state |
| 기능 | 반영 전과 복원 전 external_refs.guard로 해당 버전의 참조를 다시 검사한다. 설정 배포는 config_guard로 승인과 원격 기준을 다시 확인하고 공통 복구 경로를 사용한다. CI 후보의 gitops_revision과 main HEAD를 대조하고 불일치 시 변경 전에 보류한다. 승인된 후보의 이미지 버전을 GitOps main에 일괄 기록하고 Argo CD 동기화 및 서비스 상태를 확인한다. 배포 전 상태와 앱 UID를 확인하고 실패한 단일 이미지 커밋의 부모 트리를 새 커밋으로 복원한다. 모든 대상의 상태와 main을 재확인한다. 일 배치 제어 템플릿의 원본과 스케줄러 파일 반영도 확인한다. Redis 파드별 그룹 증거를 수집한다. |
