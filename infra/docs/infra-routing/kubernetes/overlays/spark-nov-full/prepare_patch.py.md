# kubernetes/overlays/spark-nov-full/prepare_patch.py

| 항목 | 내용 |
|---|---|
| 경로 | [prepare_patch.py](../../../../../srcs/kubernetes/overlays/spark-nov-full/prepare_patch.py) |
| 시그니처 | `def require(ok, message)` · `def env(container)` · `def prepare(current, desired)` · `def main()` |
| 파라미터 | `ok` · `message` · `container` · `current` · `desired` |
| 호출 | `main` · `SystemExit` · `after.pop` · `before.pop` · `env` · `patch.append` · `require` · `CODE.intersection` · `json.dump` · `json.dumps` · `json.loads` · `prepare` · `subprocess.check_output` · `yaml.safe_load_all` |
| 기능 | Prepare a guarded, one-time JSON patch for the existing nov-full driver. |
