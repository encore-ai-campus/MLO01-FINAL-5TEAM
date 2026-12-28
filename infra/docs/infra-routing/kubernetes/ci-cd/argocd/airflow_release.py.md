# kubernetes/ci-cd/argocd/airflow_release.py

| 항목 | 내용 |
|---|---|
| 경로 | [airflow_release.py](../../../../../srcs/kubernetes/ci-cd/argocd/airflow_release.py) |
| 시그니처 | `def release_patch(app, image)` |
| 파라미터 | `app` · `image` |
| 호출 | `json.dumps` · `json.load` · `print` · `release_patch` · `sys.exit` · `application_patch` |
| 기능 | Compatibility entry point for the existing Airflow-only JSON patch command. |
