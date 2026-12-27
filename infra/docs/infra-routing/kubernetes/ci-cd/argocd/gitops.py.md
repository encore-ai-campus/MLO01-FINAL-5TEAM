# GitOps 배포 변경안

| 항목 | 내용 |
|---|---|
| 경로 | [gitops.py](../../../../../srcs/kubernetes/ci-cd/argocd/gitops.py) |
| 시그니처 | `def git(*args)` · `def field(obj, key)` · `def render(source, target, operations)` · `def child(node, key)` · `def preview(candidate, base)` · `def main()` |
| 파라미터 | `args` · `base` · `candidate` · `key` · `node` · `obj` · `operations` · `source` · `target` |
| 호출 | `''.join` · `ValueError` · `app['images'].items` · `argparse.ArgumentParser` · `args.candidate.read_bytes` · `bool` · `changes.extend` · `child` · `deepcopy` · `difflib.unified_diff` · `edits.append` · `field` · `git` · `git('rev-parse', '--verify', 'refs/heads/deploy^{commit}').strip` · `git('rev-parse', 'HEAD').strip` · `int` · `isinstance` · `json.dumps` · `json.loads` · `len` · `main` · `obj[key].startswith` · `operation['path'].split` · `original.splitlines` · `parser.add_argument` · `parser.parse_args` · `plan['applications'].items` · `preview` · `print` · `re.fullmatch` · `release.build_plan` · `release.updates` · `render` · `set` · `sorted` · `subprocess.check_output` · `subprocess.check_output(['git', *args], cwd=release.ROOT).decode` · `sys.exit` · `updated.splitlines` · `yaml.compose` · `yaml.safe_load` |
| 기능 | 구매 전환 전용 후보를 독립적인 변경으로 표시한다. CI 후보와 HEAD를 대조하고 deploy 커밋의 웹·API·학습 이미지 및 워커 설정 차이를 JSON으로 출력한다. 미지원 후보는 전체 거절한다. |
| GitOps 전환 | GitOps main 후보를 기존 배포 브랜치의 변경안으로 변환하지 못하게 차단한다. |
