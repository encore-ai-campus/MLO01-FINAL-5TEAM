# kubernetes/ci-cd/dispatcher/ci.py

| 항목 | 내용 |
|---|---|
| 경로 | [ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/ci.py) |
| 시그니처 | `<module>` · `def read_carry(path)` · `def reuse_receipts(plan, carry)` · `def prepare(repo, base, head, full=..., carry=...)` · `def gitops_plan(plan, checkout, carry=...)` · `def model_pair(tags, root=ROOT, *, apps=...)` · `def candidate(plan, receipts, publish)` · `def task_release(result)` · `def main()` |
| 파라미터 | checkout, apps, `path` · `plan` · `carry` · `repo` · `base` · `head` · `full` · `tags` · `root` · `receipts` · `publish` · `result` |
| 호출 | gitops_plan, yaml.safe_load_all, `Path` · `main` · `ValueError` · `any` · `isinstance` · `json.loads` · `path.read_bytes` · `re.fullmatch` · `set` · `image.partition` · `detect` · `load_rules` · `reuse_receipts` · `sorted` · `subprocess.check_output` · `re.escape` · `yaml.safe_load` · `pod.count` · `pod.replace` · `template.read_text` · `OUT.glob` · `OUT.mkdir` · `argparse.ArgumentParser` · `candidate` · `image.split` · `json.dumps` · `model_pair` · `p.read_text` · `parser.add_argument` · `parser.parse_args` · `plan.get` · `prepare` · `print` · `read_carry` · `receipts.keys` · `receipts.update` · `reused.items` · `reused.keys` · `task_release` |
| 기능 | GitOps 모드에서는 main 원본과 앱 경로를 대조하고 기존 YAML은 검증만 수행한다. 현재 커밋에서 변경 대상과 보존 대상을 계획한다. 같은 커밋의 검증된 이미지 참조를 확인하고 새 이미지 영수증과 결합해 CD 후보를 만든다. |
