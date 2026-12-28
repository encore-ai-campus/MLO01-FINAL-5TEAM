# kubernetes/ci-cd/build/build_selected.py

| 항목 | 내용 |
|---|---|
| 경로 | [build_selected.py](../../../../../srcs/kubernetes/ci-cd/build/build_selected.py) |
| 시그니처 | `def selected_command(plan, *, build)` · `def main()` |
| 파라미터 | `plan` · `build` |
| 호출 | `Path` · `main` · `str` · `sys.path.insert` · `ValueError` · `git` · `git_bash.is_file` · `sorted` · `argparse.ArgumentParser` · `detect` · `json.dumps` · `load_rules` · `parser.add_argument` · `parser.error` · `parser.parse_args` · `print` · `selected_command` · `subprocess.run` |
| 기능 | Resolve changed services in the current checkout and optionally build locally. |
