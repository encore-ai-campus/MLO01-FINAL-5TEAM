# 배포 이력 기반 ConfigMap 자동 복구

| 항목 | 내용 |
|---|---|
| 경로 | [configmap_recovery.py](../../../../../srcs/kubernetes/ci-cd/argocd/configmap_recovery.py) |
| 시그니처 | `def recovery_sources(app, status, expected)` · `def eligible(app, name)` · `def targets(cd, app)` · `def missing(cd, app)` · `def source_ok(source, expected)` · `def history(cd, app, plan, gitops)` · `def candidate(docs, name, request)` · `def resolve(cd, app, requests, revisions)` · `def restore(cd, app, revision, obj, *, plan, owner, gitops)` · `def recover_app(cd, folder, plan, app, authorize)` · `def preflight(cd, folder, plan, *, authorize=...)` |
| 파라미터 | status, owner, app, name, cd, source, expected, plan, gitops, docs, request, requests, revisions, revision, obj, folder, authorize |
| 호출 | recovery_sources, recover_app, team5-configmap-recover, ContextVar.set, ContextVar.reset, deployment_policy.targets, configmap_guard.inventory, configmap_guard.lookup, configmap_guard.collect, configmap_guard.fingerprint, policy_checks.approved, release.application_file, release_lock.scopes_for, authorize, cd.get, cd.remote, cd.kube, cd.swap, cd.admission, cd.audit, yaml.safe_load_all, yaml.safe_load, re.fullmatch, base64.b64decode, hashlib.sha256, json.loads, json.dumps, os.getenv |
| 기능 | 이력이 없는 웹 서비스는 마지막 성공 동기화의 리비전과 개별 설정 증거 또는 최초 기준 해시를 대조한다. 웹 세 앱은 복구 전용 SSH로 리비전, 잠금 소유자, 이름과 해시를 전달한다. 승인된 대상의 필수 참조와 Argo CD 배포 이력을 대조해 누락된 버전별 ConfigMap을 찾는다. 잠금 안에서 승인과 참조를 다시 검사하고 없는 설정만 생성한다. 원본과 재조회 해시가 다르면 중단한다. |
