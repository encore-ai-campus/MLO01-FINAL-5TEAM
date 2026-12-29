# kubernetes/ci-cd/argocd/mlflow_handover.py

| 항목 | 내용 |
|---|---|
| 경로 | [mlflow_handover.py](../../../../../srcs/kubernetes/ci-cd/argocd/mlflow_handover.py) |
| 시그니처 | `def one(items, kind)` · `def ports(obj)` · `def service_ok(obj)` · `def probes(container)` · `def pod_contract(dep)` · `def issues(live, rendered)` · `def endpoint(items, pod, uid)` · `def image(dep)` · `def snapshot(live, rendered, revision, differences, runtime)` · `def proof_for(snapshot, proof)` · `def activation(current, evidence, app)` |
| 파라미터 | `live` · `rendered` · `revision` · `differences` · `runtime` · `proof` · `evidence` · `app` |
| 호출 | `release.non_evicted_pods` · `hashlib.sha256` · `pod_contract` · `endpoint` · `proof_for` |
| 기능 | 단일 파드와 Service의 연결, 기존 이미지와 GitOps digest, 이전·이후 실험 및 아티팩트 해시와 동기화 이력을 확인한다. 클러스터에 적용하거나 성공 기록을 만들지 않는다. |
