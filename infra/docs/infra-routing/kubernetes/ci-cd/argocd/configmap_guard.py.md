# 배포 중 ConfigMap 보존 검사

| 항목 | 내용 |
|---|---|
| 경로 | [configmap_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/configmap_guard.py) |
| 시그니처 | `def _lookup_batch(cd, names, reject_deleting)` · `def pod_selector(deployment)` · `def freeze_references(active, history, optional, found)` · `def check(cd, app, deployment, pods, previous=...)` · `def collect(pod, required, optional)` · `def fingerprint(item)` · `def lookup(cd, names, *, reject_deleting=...)` · `def unavailable(found, needed)` · `def inventory(cd, deployment, selector, pods)` · `def check(cd, app, deployment, selector, pods, previous=...)` · `def before_change(cd, app, state)` |
| 파라미터 | pod, required, optional, item, cd, names, reject_deleting, found, needed, app, deployment, selector, pods, previous, state |
| 호출 | external_refs.references, collect, fingerprint, inventory, lookup, unavailable, cd.get, cd.kube, cd.audit, re.fullmatch, json.loads, json.dumps, hashlib.sha256 |
| 기능 | SSH 한도에 맞춰 ConfigMap 이름을 80개씩 나눠 전체 보호 대상을 조회한다. 복구 단계와 참조 목록 및 내용 해시 계산을 공유한다. 삭제 중인 객체는 복구 대상에서 거부한다. Deployment, 파드와 소유 ReplicaSet이 참조하는 ConfigMap과 키를 확인한다. 기존 보호 목록과 현재 설정 해시를 남기고 변경 직전·배포 후·복구 후에 재검사한다. |
