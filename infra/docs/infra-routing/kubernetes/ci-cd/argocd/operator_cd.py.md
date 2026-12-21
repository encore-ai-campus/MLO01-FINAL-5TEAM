# 중지된 SparkApplication 이미지 준비

| 항목 | 내용 |
|---|---|
| 경로 | [operator_cd.py](../../../../../srcs/kubernetes/ci-cd/argocd/operator_cd.py) |
| 시그니처 | `def plan(candidate)` · `def source_for(app, image)` · `def application(cd, app)` · `def legacy_guard(cd, app)` · `def idle(cd, app)` · `def check_idle(cd, name, live)` · `def baseline(cd, app, item)` · `def synchronize(cd, app, record, owner, revision, recovering=...)` · `def deploy(cd, folder, revision, records)` |
| 파라미터 | `candidate` · `app` · `image` · `cd` · `name` · `live` · `item` · `record` · `owner` · `revision` · `recovering` · `folder` · `records` |
| 호출 | `Path` · `re.compile` · `re.escape` · `str` · `sys.path.insert` · `ci.inputs` · `ci.release` · `receipt.split` · `ValueError` · `ci.APPS.values` · `json.dumps` · `next` · `source.get` · `source.pop` · `yaml.safe_dump` · `yaml.safe_load` · `cd.need` · `cd.remote` · `current.get` · `json.loads` · `spec.get` · `cd.get` · `check_idle` · `len` · `name.removesuffix` · `all` · `any` · `live.get` · `meta.get` · `r.get` · `state.get` · `PIN.fullmatch` · `application` · `dict` · `idle` · `re.fullmatch` · `source_for` · `cd.admission` · `cd.audit` · `release_lock.scopes_for` · `yaml.safe_load_all` · `print` · `records.items` · `synchronize` |
| 기능 | SparkApplication을 일시정지 상태로 유지하며 이미지만 교체한다. 동기화와 복구 시 이 앱의 잠금 및 드라이버·실행기 상태를 다시 검사한다. |
