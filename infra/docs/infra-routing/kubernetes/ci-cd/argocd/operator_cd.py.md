# 중지된 SparkApplication 이미지 준비

| 항목 | 내용 |
|---|---|
| 경로 | [operator_cd.py](../../../../../srcs/kubernetes/ci-cd/argocd/operator_cd.py) |
| 시그니처 | `def plan(candidate)` · `def source_for(app, image)` · `def application(cd, app)` · `def legacy_guard(cd, app)` · `def idle(cd, app)` · `def check_idle(cd, name, live)` · `def baseline(cd, app, item)` · `def synchronize(cd, app, record, owner, revision, recovering=...)` · `def deploy(cd, folder, revision, records)` |
| 파라미터 | `candidate` · `app` · `image` · `cd` · `name` · `live` · `item` · `record` · `owner` · `revision` · `recovering` · `folder` · `records` |
| 호출 | `Path` · `re.compile` · `re.escape` · `str` · `sys.path.insert` · `ci.inputs` · `ci.release` · `receipt.split` · `ValueError` · `ci.APPS.values` · `json.dumps` · `next` · `source.get` · `source.pop` · `yaml.safe_dump` · `yaml.safe_load` · `cd.need` · `cd.remote` · `current.get` · `json.loads` · `spec.get` · `cd.get` · `check_idle` · `len` · `name.removesuffix` · `all` · `any` · `live.get` · `meta.get` · `r.get` · `state.get` · `PIN.fullmatch` · `application` · `dict` · `idle` · `re.fullmatch` · `source_for` · `cd.admission` · `cd.audit` · `yaml.safe_load_all` · `print` · `records.items` · `synchronize` |
| 기능 | 중지 상태에서 이미지 변경을 제한하고 기존 판정·Delta의 배포와 복구 전에 같은 작업의 Operator 상태와 잔여 파드를 확인한다. |
