# kubernetes/ci-cd/argocd/airflow_policy.py

| 항목 | 내용 |
|---|---|
| 경로 | [airflow_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/airflow_policy.py) |
| 시그니처 | `def export_valid(data, run)` · `def material_file(value, root)` · `def material_root(data)` · `def materials_valid(data, schedule)` · `class PolicyError(ValueError)` · `def check_ignore_rules(rules, options)` · `def protected_map(target)` · `def check_paths(name, paths)` · `def check_application(spec)` |
| 파라미터 | `run` · `value` · `root` · `data` · `schedule` · `rules` · `options` · `target` · `name` · `paths` · `spec` |
| 호출 | `export_valid` · `PurePosixPath` · `value.isprintable` · `str` · `value.strip` · `data.get` · `all` · `material_file` · `set(MATERIAL_KEYS).intersection` · `datetime` · `timedelta` · `material_root` · `bool` · `PolicyError` · `isinstance` · `len` · `rule.get` · `seen.add` · `set` · `v.split` · `re.fullmatch` · `target.get` · `RUNTIME_FIELDS.get` · `path.startswith` · `any` · `check_ignore_rules` · `check_paths` · `entry.get` · `json.loads` · `op.get` · `protected_map` · `spec.get` |
| 기능 | #529 TRAINING_SOURCE는 새 실행 ID와 분리된 nov-full-20261212 경로 및 실행별 자동 수집 계획을 요구한다. DAG가 고정하는 ML_EXPECTED_TRAINING_SOURCE와 ML_EXPECTED_COLLECT_CONFIG의 외부 주입을 거부한다. 수집 계획이 있으면 자동 게시와 실행별 plans 경로를 요구한다. export_valid는 자동 내보내기 사용 시 재생 ID별 카탈로그, _ml 마감 목록과 완료 해시 경로가 일치하는지 검사한다. 외부 airflow-training이 이 값을 관리한다. 기존 Airflow 패치와 차이 무시 범위를 제한한다. 외부 `airflow-training`에 재학습 자료 목록을 지정하면 재생 마감과 주기, 공유 경로, 체크섬 값 또는 체크섬 파일 중 하나를 검사한다. Jenkins가 PVC 파일을 읽지 않는다. |
