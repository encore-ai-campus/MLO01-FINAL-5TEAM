# kubernetes/ci-cd/dispatcher/ci.py

| 항목 | 내용 |
|---|---|
| 경로 | [ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/ci.py) |
| 시그니처 | `<module>` · `def read_carry(path)` · `def reuse_receipts(plan, carry)` · `def prepare(repo, base, head, full=..., carry=...)` · `def gitops_plan(plan, checkout, carry=...)` · `def model_pair(tags, root=ROOT, *, apps=...)` · `def image_leaders(builds, pair)` · `def candidate(plan, receipts, publish)` · `def task_release(result)` · `def main()` |
| 파라미터 | builds, pair, checkout, apps, `path` · `plan` · `carry` · `repo` · `base` · `head` · `full` · `tags` · `root` · `receipts` · `publish` · `result` |
| 호출 | image_leaders, matches, load_rules, gitops_plan, yaml.safe_load_all, `Path` · `main` · `ValueError` · `any` · `isinstance` · `json.loads` · `path.read_bytes` · `re.fullmatch` · `set` · `image.partition` · `detect` · `load_rules` · `reuse_receipts` · `sorted` · `subprocess.check_output` · `re.escape` · `yaml.safe_load` · `pod.count` · `pod.replace` · `template.read_text` · `OUT.glob` · `OUT.mkdir` · `argparse.ArgumentParser` · `candidate` · `image.split` · `json.dumps` · `model_pair` · `p.read_text` · `parser.add_argument` · `parser.parse_args` · `plan.get` · `prepare` · `print` · `read_carry` · `receipts.keys` · `receipts.update` · `reused.items` · `reused.keys` · `task_release` |
| 기능 | 일반 DAG 변경과 대기 후보를 검사하고 세 파일의 해시를 기록한다. 전용 워커를 독립적인 빌드 대상으로 등록한다. 신규 빌드와 호환성 검사 실행 목록을 분리해 재사용 시에도 API·ML 검사를 한 번 배정한다. GitOps 모드에서는 호환성 검사 기준인 main 전체 SHA를 후보에 기록한다. GitOps 모드에서는 main 원본과 앱 경로를 대조하고 기존 YAML은 검증만 수행한다. matches와 load_rules로 파일을 분류해 이미지 후보와 분리하고 대기 중인 설정 변경은 중단한다. 현재 커밋에서 변경 대상과 보존 대상을 계획한다. 같은 커밋의 검증된 이미지 참조를 확인하고 새 이미지 영수증과 결합해 CD 후보를 만든다. |
