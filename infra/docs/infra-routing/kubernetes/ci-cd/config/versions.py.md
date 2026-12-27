# kubernetes/ci-cd/config/versions.py

| 항목 | 내용 |
|---|---|
| 경로 | [versions.py](../../../../../srcs/kubernetes/ci-cd/config/versions.py) |
| 시그니처 | `def validate_images(name, pod, *, gitops=...)` · `def same_digest(expected, observed)` · `def compare_deployment(name, refs, snapshot)` · `def compare_job(name, refs, snapshot)` · `def airflow_override_warnings(app)` · `def compare_worker(config, snapshot)` · `def compare_bindings(patches, snapshot, *, absent_optional=...)` · `def main()` |
| 파라미터 | `name` · `pod` · `expected` · `observed` · `refs` · `snapshot` · `app` · `config` · `patches` · `absent_optional` |
| 호출 | `Path` · `main` · `ValueError` · `e.get` · `len` · `pod.get` · `re.escape` · `re.fullmatch` · `refs.items` · `refs.values` · `set` · `expected.split` · `observed.removeprefix` · `repo.split` · `any` · `image.split` · `k.startswith` · `p.get` · `same_digest` · `containers.keys` · `latest.split` · `max` · `print` · `refs.keys` · `s.get` · `sorted` · `app.get` · `check_ignore_rules` · `check_paths` · `patch.get` · `protected_map` · `str` · `target.get` · `warnings.append` · `bound.add` · `c.get` · `code.add` · `inventory.items` · `isinstance` · `key.endswith` · `key.split` · `key.startswith` · `mount.get` · `ref.get` · `workloads.items` · `absent_optional.update` · `active.items` · `active.keys` · `airflow_override_warnings` · `argparse.ArgumentParser` · `args.snapshot.read_text` · `check.active_workloads` · `check.check` · `check.documents` · `check.read` · `check.workload` · `compare_bindings` · `compare_deployment` · `compare_job` · `compare_worker` · `dict` · `groups.items` · `json.loads` · `parser.add_argument` · `parser.parse_args` · `rules.keys` · `validate_images` |
| 기능 | 워커 전용 CI 참조 및 최초 이관 digest만 허용한다. Offline release checks. The optional snapshot is a sanitized audit export. |
| GitOps 전환 | GitOps 렌더링 결과의 이미지 태그와 digest를 워크로드별 허용 규칙으로 검사한다. |
