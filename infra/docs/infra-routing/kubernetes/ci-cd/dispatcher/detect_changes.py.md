# kubernetes/ci-cd/dispatcher/detect_changes.py

| 항목 | 내용 |
|---|---|
| 경로 | [detect_changes.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/detect_changes.py) |
| 시그니처 | `<module>` · `def load_rules(path=CONFIG)` · `def load_rules.validate_list(values)` · `def matches(path, patterns)` · `def plan(paths, rules, *, bootstrap=..., full=..., present=..., carry=...)` · `def plan.targets(job)` · `def git(repo, *args)` · `def detect(repo, base, head, rules, *, full=..., carry=...)` · `def detect.resolve(revision)` · `def main()` |
| 파라미터 | `path` · `values` · `patterns` · `paths` · `rules` · `bootstrap` · `full` · `present` · `carry` · `job` · `repo` · `args` · `base` · `head` · `revision` |
| 호출 | `Path` · `main` · `ValueError` · `all` · `images.add` · `isinstance` · `matches` · `optional.items` · `path.read_text` · `pipeline.get` · `rules.items` · `set` · `validate_list` · `yaml.safe_load` · `v.strip` · `fnmatchcase` · `path.count` · `path.startswith` · `pattern.count` · `pattern.endswith` · `PurePosixPath` · `bool` · `builds.add` · `builds.update` · `checks.add` · `checks.update` · `ignored.append` · `images.items` · `jobs.get` · `len` · `manifests.add` · `manifests.update` · `p.name.startswith` · `p.suffix.lower` · `pipelines.items` · `pipelines.values` · `sorted` · `spec.get` · `targets` · `unmapped.append` · `subprocess.check_output` · `any` · `diff.split` · `entries.split` · `git` · `item.decode` · `p.decode` · `plan` · `resolve` · `Path.cwd` · `argparse.ArgumentParser` · `detect` · `json.dumps` · `load_rules` · `parser.add_argument` · `parser.error` · `parser.parse_args` · `print` · `str` |
| 기능 | exclude에 일치한 파일을 해당 파이프라인에서 건너뛴다. Git 변경 및 대기에서 이어받은 서비스별 이미지·매니페스트 범위를 함께 계산한다. 최신 커밋에서 대상이 빠졌거나 분류되지 않으면 배포 후보 생성을 멈춘다. |
