# 배포 이력 기반 ConfigMap 자동 복구

| 항목 | 내용 |
|---|---|
| 경로 | [configmap_recovery.py](../../../../../srcs/kubernetes/ci-cd/argocd/configmap_recovery.py) |
| 시그니처 | `def eligible(app, name)` · `def targets(cd, app)` · `def missing(cd, app)` · `def source_ok(source, expected)` · `def history(cd, app, plan, gitops)` · `def candidate(docs, name, request)` · `def resolve(cd, app, requests, revisions)` · `def restore(cd, app, revision, obj)` · `def preflight(cd, folder, plan, *, authorize=...)` |
| 파라미터 | app, name, cd, source, expected, plan, gitops, docs, request, requests, revisions, revision, obj, folder, authorize |
| 호출 | deployment_policy.targets, configmap_guard.inventory, configmap_guard.lookup, configmap_guard.collect, configmap_guard.fingerprint, policy_checks.approved, release.application_file, release_lock.scopes_for, authorize, cd.get, cd.remote, cd.kube, cd.swap, cd.admission, cd.audit, yaml.safe_load_all, yaml.safe_load, re.fullmatch, base64.b64decode, hashlib.sha256, json.loads, json.dumps, os.getenv |
| 기능 | 승인된 대상의 필수 참조와 Argo CD 배포 이력을 대조해 누락된 버전별 ConfigMap을 찾는다. 잠금 안에서 승인과 참조를 다시 검사하고 없는 설정만 생성한다. 원본과 재조회 해시가 다르면 중단한다. |
