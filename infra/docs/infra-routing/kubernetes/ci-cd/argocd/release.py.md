# kubernetes/ci-cd/argocd/release.py

| 항목 | 내용 |
|---|---|
| 경로 | [release.py](../../../../../srcs/kubernetes/ci-cd/argocd/release.py) |
| 시그니처 | `def replace_image(slot, name, image, field=...)` · `def updates(target, image)` · `def load_rules()` · `def build_plan(candidate, *, feedback, profile=..., streams=...)` · `def patches(name, item, app)` · `def application_file(name)` · `def preview(plan)` · `def current_worker(app)` · `def worker_to_guard(item, app, live)` · `def validate_live(plan, name, app, *, finished=...)` · `def unique(entries)` · `def main()` |
| 파라미터 | `slot` · `name` · `image` · `field` · `target` · `candidate` · `feedback` · `profile` · `streams` · `item` · `app` · `plan` · `live` · `finished` · `entries` |
| 호출 | `Path` · `main` · `sys.exit` · `APP.get` · `entries.append` · `enumerate` · `images.manifest_patch` · `operations.extend` · `replace_image` · `yaml.safe_load` · `PATHS.get` · `ValueError` · `isinstance` · `list` · `load_rules` · `re.escape` · `re.fullmatch` · `review.append` · `selected.setdefault` · `set` · `sorted` · `spec.get` · `targets.extend` · `type` · `images.release_patch` · `updates` · `application_file` · `json.dumps` · `patches` · `images.image_commit` · `json.loads` · `patch.get` · `current_worker` · `any` · `len` · `p.get` · `status.get` · `argparse.ArgumentParser` · `args.candidate.read_bytes` · `args.worker_file.read_bytes` · `bool` · `build_plan` · `json.load` · `os.environ.get` · `parser.add_argument` · `parser.parse_args` · `preview` · `print` · `subprocess.check_output` · `validate_live` · `worker_to_guard` |
| 기능 | GitOps 모드에서 DAG 세 파일과 CI 후보의 해시를 다시 대조한다. CI 후보의 GitOps 기준 유무와 CD 모드가 다르면 중단한다. Resolve a CI candidate into an offline Argo CD plan. No cluster or SSH client here. |
