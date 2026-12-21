# kubernetes/ci-cd/argocd/airflow_policy.py

| 항목 | 내용 |
|---|---|
| 경로 | [airflow_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/airflow_policy.py) |
| 시그니처 | `class PolicyError(ValueError)` · `def check_ignore_rules(rules, options)` · `def protected_map(target)` · `def check_paths(name, paths)` · `def check_application(spec)` |
| 파라미터 | `rules` · `options` · `target` · `name` · `paths` · `spec` |
| 호출 | `PolicyError` · `isinstance` · `len` · `rule.get` · `seen.add` · `set` · `v.split` · `re.fullmatch` · `target.get` · `RUNTIME_FIELDS.get` · `path.startswith` · `any` · `check_ignore_rules` · `check_paths` · `entry.get` · `json.loads` · `op.get` · `protected_map` · `spec.get` |
| 기능 | Airflow ConfigMap ownership shared by offline CI and the CD patch builder. |
