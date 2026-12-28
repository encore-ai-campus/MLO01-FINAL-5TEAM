# kubernetes/ci-cd/argocd/image_release.py

| 항목 | 내용 |
|---|---|
| 경로 | [image_release.py](../../../../../srcs/kubernetes/ci-cd/argocd/image_release.py) |
| 시그니처 | `def image_commit(name, image)` · `def candidate_image(name, candidate)` · `def manifest_patch(name, image)` · `def legacy_image_ops(name, images)` · `def application_patch(app, name, image)` · `def release_patch(app, name, path, updates)` · `def upsert_patch(patches, entry)` · `def upsert_patch.shape(items)` · `def main(action, name, *args)` |
| 파라미터 | `name` · `image` · `candidate` · `images` · `app` · `path` · `updates` · `patches` · `entry` · `items` · `action` · `args` |
| 호출 | `main` · `sys.exit` · `ValueError` · `re.fullmatch` · `image_commit` · `isinstance` · `type` · `operations.extend` · `enumerate` · `ops.append` · `re.split` · `value.partition` · `manifest_patch` · `release_patch` · `airflow_policy.check_application` · `any` · `app.get` · `config.get` · `dest.get` · `json.dumps` · `legacy_image_ops` · `meta.get` · `ops.extend` · `source.get` · `spec.get` · `upsert_patch` · `json.loads` · `len` · `p.get` · `set` · `shape` · `Path` · `application_patch` · `candidate_image` · `json.load` · `print` |
| 기능 | GitOps 후보를 직접 이미지 패치에 쓰지 못하게 하고 자동 동기화가 설정된 앱의 단일·일괄 패치를 거부한다. Validate CI receipts and build version-guarded Argo CD patches offline. |
