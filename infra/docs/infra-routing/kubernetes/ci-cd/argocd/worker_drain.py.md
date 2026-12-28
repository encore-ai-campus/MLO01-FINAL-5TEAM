# 워커 교체 전 작업 마무리

| 항목 | 내용 |
|---|---|
| 경로 | [worker_drain.py](../../../../../srcs/kubernetes/ci-cd/argocd/worker_drain.py) |
| 시그니처 | `def check_spec(spec)` · `def identity(pod, container)` · `def current(cd, app)` · `def command(cd, record, operation)` · `def requested(folder, app, pod)` · `def wait(cd, folder, app)` · `def verify(cd, folder, app)` · `def cleanup(cd, folder, unsafe_workers)` |
| 파라미터 | `spec` · `pod` · `container` · `cd` · `app` · `record` · `operation` · `folder` · `unsafe_workers` |
| 호출 | `RuntimeError` · `spec.get` · `dict` · `any` · `cd.get` · `cd.need` · `check_spec` · `identity` · `ref.get` · `cd.kube` · `cd.audit` · `command` · `current` · `json.dumps` · `json.loads` · `monotonic` · `path.exists` · `path.read_bytes` · `path.write_text` · `policy_checks.Deferred` · `requested` · `sleep` · `uuid.uuid4` · `failed.add` · `folder.glob` · `set` · `type` |
| 기능 | 정확한 파드·컨테이너에 작업 수신 정지를 요청한다. 동일 파드가 작업 완료를 알릴 때까지 기다리고, 필요한 경우 그 요청만 해제한다. |
