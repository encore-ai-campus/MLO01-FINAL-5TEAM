# kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/kustomization.yaml](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/kustomization.yaml) |
| 시그니처 | `variables`, `Kustomization` |
| 파라미터 | `apiVersion`, `kind`, `resources`, `configMapGenerator`, `patches` |
| 호출 | `base`, `airflow-managed-dags`, `airflow-hybrid`, `airflow-hybrid-policy`, `Deployment/airflow` |
| 기능 | Airflow 기본 앱 위에 두 DAG의 분기 코드와 API·스케줄러 정책을 구성한다. 기존 워커 템플릿과 외부 시험 설정은 유지한다. |
