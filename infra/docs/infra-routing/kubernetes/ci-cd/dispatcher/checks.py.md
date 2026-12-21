# kubernetes/ci-cd/dispatcher/checks.py

| 항목 | 내용 |
|---|---|
| 경로 | [checks.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/checks.py) |
| 시그니처 | `<module>` · `def python(*args)` · `def validate_files(paths)` · `def main()` |
| 파라미터 | `args` · `paths` |
| 호출 | `Path` · `main` · `subprocess.run` · `compile` · `file.is_file` · `file.is_symlink` · `file.read_bytes` · `file.read_text` · `json.loads` · `list` · `yaml.safe_load_all` · `plan.get` · `python` · `set` · `validate_files` |
| 기능 | Git 변경 파일과 대기 후보에서 이어받은 설정 파일을 검증한다. 계획이 지정한 검사와 공통 회귀 테스트를 실행한다. |
