# kubernetes/ci-cd/argocd/stream_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [stream_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/stream_guard.py) |
| 시그니처 | `def require(ok, reason)` · `def active(jobs, scope=...)` · `def read_guard(*args)` · `def resolved(container, maps)` · `def writers(app)` · `def stable(app, live)` · `def signature(pod, app=...)` · `def check(app, desired, live, maps, jobs, probe, expected_run, image, phase, before=...)` · `def check.flag(key)` · `def same_input(first, second)` · `def main(workdir, app, deployment, phase)` · `def main.load(name)` |
| 파라미터 | `args` · `ok` · `reason` · `jobs` · `scope` · `container` · `maps` · `pod` · `app` · `desired` · `live` · `probe` · `expected_run` · `image` · `phase` · `before` · `key` · `first` · `second` · `workdir` · `deployment` · `name` |
| 호출 | `main` · `str` · `sys.exit` · `type` · `ValueError` · `any` · `c.get` · `job_guard.pending` · `job_guard.blocking` · `read_guard` · `rollout.get` · `container.get` · `item.get` · `ref.get` · `require` · `data.items` · `env.items` · `isinstance` · `len` · `pod.get` · `source.items` · `v.get` · `active` · `all` · `arg.startswith` · `current.get` · `e.get` · `entry.get` · `fingerprint` · `flag` · `positions.items` · `positions.keys` · `positions.values` · `resolved` · `signature` · `spec.get` · `status.get` · `values.items` · `tokens.count` · `tokens.index` · `Path` · `check` · `json.dumps` · `load` · `print` · `root.glob` · `same_input` · `yaml.safe_load_all` · `json.loads` · writers · stable · os.getenv |
| 기능 | 단순 목록에서는 중지된 미완료 Job도 대기 대상으로 본다. 배포 기록이 있는 실행에서는 정책·파드를 다시 조회한다. 세 컨슈머의 직접 지정 및 상속된 그룹 ID 재정의를 차단한다. GitOps Redis 3개와 나머지 단일 처리자, 실행 ID와 처리 위치, 설정과 이미지 일치를 검사한다. 배포 잠금에서 재생·일 마감 Job과 Redis 복구 Job이 실행 중인지 각각 조회할 수 있다. Redis 그룹 확인 결과와 초기화 컨테이너를 대조한다. |
