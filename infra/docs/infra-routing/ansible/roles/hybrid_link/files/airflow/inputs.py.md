# inputs.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/inputs.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/inputs.py) |
| 시그니처 | `<module>`, `def input_paths(shared: Path, context: dict, env: dict) -> list[Path]`, `def input_paths.collect(path, *, tree=...)`, `def input_paths.artifact(ref, base=...)`, `def input_paths.document(ref, base=...)`, `def input_paths.samples(ref, base=...)`, `def input_paths.release(ref)`, `def input_paths.snapshot(folder)` |
| 파라미터 | `shared`, `context`, `env`, `path`, `tree`, `ref`, `base`, `folder` |
| 호출 | `collect`, `artifact`, `document`, `samples`, `release`, `snapshot`, `json.loads`, `Path.lstat`, `stat.S_ISLNK` |
| 기능 | 추천·구매 전환 모델별 입력 명세와 준비 결과에서 전달할 파일을 선별한다. |
