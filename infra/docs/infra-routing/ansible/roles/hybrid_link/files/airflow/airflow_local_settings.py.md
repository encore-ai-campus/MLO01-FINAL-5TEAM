# airflow_local_settings.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py) |
| 시그니처 | `<module>`, `def task_instance_mutation_hook(task_instance, dag_run)` |
| 파라미터 | `training_location`, `task_instance`, `dag_run` |
| 호출 | `k8s.V1ResourceRequirements`, `k8s.V1Container`, `k8s.V1VolumeMount`, `k8s.V1SecretVolumeSource`, `k8s.V1ConfigMapVolumeSource`, `k8s.V1Pod` |
| 기능 | 공통 DAG의 하이브리드 학습·비교 인스턴스 네 종류만 메모리 요청 1Gi로 지정하고 전용 코드와 SSH 키를 연결한다. |
