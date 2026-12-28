# 서비스별 복구 버전 선택

| 항목 | 내용 |
|---|---|
| 경로 | [recovery.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/recovery.py) |
| 시그니처 | `def select(target, phase, root, repo)` · `def candidate(target, head, root, repo)` · `def validate(request, target, enabled, root, repo)` · `def rebuild(target, root, repo, out)` · `def main()` |
| 파라미터 | `target` · `phase` · `root` · `repo` · `head` · `request` · `enabled` · `out` |
| 호출 | `main` · `Path` · `ValueError` · `dict` · `len` · `re.escape` · `re.fullmatch` · `rules.items` · `spec.get` · `subprocess.run` · `success.read` · `success.receipt` · `yaml.safe_load` · `select` · `candidate` · `success.require_mount` · `str` · `argparse.ArgumentParser` · `json.dumps` · `out.mkdir` · `parser.add_argument` · `parser.parse_args` · `print` · `rebuild` · `subprocess.check_output` |
| 기능 | 선택한 대상의 성공 이력과 dev 조상을 확인하고 CI 재빌드 소스 또는 CD 재배포 후보를 만든다. |
