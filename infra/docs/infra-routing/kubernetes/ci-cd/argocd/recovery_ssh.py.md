# ConfigMap 복구 전용 SSH 명령 제한

| 항목 | 내용 |
|---|---|
| 경로 | [recovery_ssh.py](../../../../../srcs/kubernetes/ci-cd/argocd/recovery_ssh.py) |
| 시그니처 | `def require(ok)` · `class Server()` · `def Server.run(self, args, body=...)` · `def Server.kube(self, *args, body=...)` · `def Server.get(self, *args)` · `def Server.remote(self, *args)` · `def Server.audit(self, *args, **kwargs)` · `def restore(server, app, mode, base, rev, owner, name, digest)` · `def change_lock(server, raw)` · `def workload(item, kind)` · `def dispatch(server, command)` |
| 파라미터 | ok, args, body, kwargs, server, app, mode, base, rev, owner, name, digest, raw, item, kind, command |
| 호출 | configmap_recovery.history, configmap_recovery.resolve, configmap_recovery.targets, configmap_recovery.missing, configmap_guard.collect, configmap_guard.lookup, release_lock.change_owners, release_lock.check_owners, shlex.split, subprocess.run, kubectl, argocd |
| 기능 | 이력 부재 시 서버가 마지막 동기화에서 검증한 리비전과 이름으로만 원본 조회를 제한한다. 허용된 세 앱의 참조와 이력을 조회한다. 잠금 소유자와 원본 해시를 대조하고 누락된 설정만 복구한다. 일반 셸과 임의 리소스 변경은 거부한다. |
