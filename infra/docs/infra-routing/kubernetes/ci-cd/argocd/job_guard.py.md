# kubernetes/ci-cd/argocd/job_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [job_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/job_guard.py) |
| 시그니처 | `def scopes(job)` · `def pending(jobs, scope=...)` · `def stopped(job)` · `def items(data, kind)` · `def attached(pod, job)` · `def drained(pods, jobs)` · `def normalized(spec)` · `def current(obj, target)` · `def covered(inventory, names)` · `def blocking(inventory, scope=..., *, get=..., evidence=...)` |
| 파라미터 | `job` · `jobs` · `scope` · `data` · `kind` · `pod` · `pods` · `spec` · `obj` · `target` · `inventory` · `names` · `get` · `evidence` |
| 호출 | `pending` · `scopes` · `stopped` · `items` · `get` · `covered` · `yaml.safe_load_all` · `current` · `normalized` · `drained` · `attached` |
| 기능 | 재생·일 마감·Redis 복구 Job의 중지 요청과 확인 상태를 구분한다. 생성과 재개를 차단하는 해당 정책과 바인딩이 검토한 정의와 일치하고 관련 파드가 모두 종료돼야 중지된 Job을 대기 목록에서 제외한다. 증빙이 불완전하면 배포를 보류하거나 검사를 중단한다. |
