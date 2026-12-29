# 외부 실행 코드와 개발 소스 대조

| 항목 | 내용 |
|---|---|
| 경로 | [runtime_code.py](../../../../../srcs/kubernetes/ci-cd/argocd/runtime_code.py) |
| 시그니처 | `def redis_mode(pod)` · `def legacy_digest()` · `class Mount(NamedTuple)` · `def require(ok, reason)` · `def targets(apps)` · `def check_mount(dep, pod)` · `def bindings(rendered, rules)` · `def digest(raw)` · `def source_digest(spec, key)` · `def snapshot(docs)` · `def verify(apps, hashes, *, redis=...)` · `def live_check(cd, apps)` · `def unique(pairs)` |
| 파라미터 | `redis` · `spec` · `key` · `rendered` · `rules` · `apps` · `dep` · `pod` · `docs` · `hashes` · `cd` · `pairs` · `raw` · `ok` · `reason` |
| 호출 | `redis_mode` · `legacy_digest` · `PurePosixPath` · `source_digest` · `path.resolve` · `path.read_bytes` · `targets` · `check_mount` · `require` · `digest` · `hashlib.sha256` · `cd.get` · `snapshot` · `verify` · `json.load` |
| 기능 | 기존 컨슈머는 승인된 마운트만 허용한다. 새 이미지에서 두 모듈과 stream.py, 감시기의 redis_recovery_ready.py를 덮는 마운트를 차단한다. Redis 복구 감시기는 #211 진입점과 분할 검증 모듈의 텍스트 사본을 고정 해시와 대조하고 컨슈머의 원본을 별도로 검사한다. 프론트·Redis·Delta가 외부 ConfigMap에서 읽는 파일과 마운트를 검사한다. 전환, 배포, 복구 시 CRLF를 LF로 통일한 다음 승인된 소스와 내용 해시를 대조한다. 기준이 없는 파일은 차단하고 표준 입력으로 받은 공개 ConfigMap의 파일 내용은 출력하지 않는다. |
