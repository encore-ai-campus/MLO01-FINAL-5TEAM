# 배포 중 ConfigMap 보존 검사

| 항목 | 내용 |
|---|---|
| 경로 | [configmap_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/configmap_guard.py) |
| 시그니처 | `def collect(pod, required, optional)` · `def lookup(cd, names)` · `def unavailable(found, needed)` · `def check(cd, app, deployment, selector, pods, previous=...)` · `def before_change(cd, app, state)` |
| 파라미터 | pod, required, optional, cd, names, found, needed, app, deployment, selector, pods, previous, state |
| 호출 | external_refs.references, collect, lookup, unavailable, cd.get, cd.kube, cd.audit, re.fullmatch, json.loads, json.dumps, hashlib.sha256 |
| 기능 | Deployment, 파드와 소유 ReplicaSet이 참조하는 ConfigMap과 키를 확인한다. 기존 보호 목록과 현재 설정 해시를 남기고 변경 직전·배포 후·복구 후에 재검사한다. |
