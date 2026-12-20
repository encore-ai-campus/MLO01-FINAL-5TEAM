# kubernetes/airflow/dags/common_model_retraining.py

| 항목 | 내용 |
|---|---|
| 경로 | [common_model_retraining.py](../../../../../srcs/kubernetes/airflow/dags/common_model_retraining.py) |
| 시그니처 | `def registration_pod()` · `def wait_for_ml_release(context)` |
| 파라미터 | `context` |
| 호출 | `ValueError` · `common_model_retraining.get_task` · `configured_dag` · `os.environ.get` · `registration_pod` · `timedelta` · `k8s.V1Container` · `k8s.V1EnvVar` · `k8s.V1EnvVarSource` · `k8s.V1Pod` · `k8s.V1PodSpec` · `k8s.V1SecretKeySelector` · `AirflowRescheduleException` · `datetime.now` · `os.stat` |
| 기능 | 주요 진입점은 `registration_pod` · `wait_for_ml_release`이다. |
