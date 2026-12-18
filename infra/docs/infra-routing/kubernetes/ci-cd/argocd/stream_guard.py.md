# kubernetes/ci-cd/argocd/stream_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [stream_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/stream_guard.py) |
| 시그니처 | `def require(ok, reason)` · `def active(jobs, scope=...)` · `def resolved(container, maps)` · `def signature(pod)` · `def check(app, desired, live, maps, jobs, probe, expected_run, image, phase, before=...)` · `def check.flag(key)` · `def same_input(first, second)` · `def main(workdir, app, deployment, phase)` · `def main.load(name)` |
| 파라미터 | `ok` · `reason` · `jobs` · `scope` · `container` · `maps` · `pod` · `app` · `desired` · `live` · `probe` · `expected_run` · `image` · `phase` · `before` · `key` · `first` · `second` · `workdir` · `deployment` · `name` |
| 호출 | `main` · `str` · `sys.exit` · `type` · `ValueError` · `any` · `c.get` · `job.get` · `meta.get` · `n.startswith` · `template.get` · `container.get` · `item.get` · `ref.get` · `require` · `data.items` · `env.items` · `isinstance` · `len` · `pod.get` · `source.items` · `v.get` · `active` · `all` · `arg.startswith` · `current.get` · `e.get` · `entry.get` · `fingerprint` · `flag` · `positions.items` · `positions.keys` · `positions.values` · `resolved` · `signature` · `spec.get` · `status.get` · `values.items` · `tokens.count` · `tokens.index` · `Path` · `check` · `json.dumps` · `load` · `print` · `root.glob` · `same_input` · `yaml.safe_load_all` · `json.loads` |
| 기능 | 스트리밍 단일 작성자, 실행 ID와 처리 위치, 설정과 이미지 일치를 검사한다. 배포 잠금에서 재생·일 마감 Job과 Redis 복구 Job이 실행 중인지 각각 조회할 수 있다. |
