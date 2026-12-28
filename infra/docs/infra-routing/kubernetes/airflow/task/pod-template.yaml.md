# kubernetes/airflow/task/pod-template.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [pod-template.yaml](../../../../../srcs/kubernetes/airflow/task/pod-template.yaml) |
| 시그니처 | `Pod/airflow-close-day` |
| 파라미터 | `v1` · `base` · `AIRFLOW__CORE__LOAD_EXAMPLES` · `AIRFLOW__CORE__DAG_IGNORE_FILE_SYNTAX` · `AIRFLOW__CORE__DAGS_FOLDER` · `AIRFLOW__CORE__EXECUTION_API_SERVER_URL` · `AIRFLOW__LOGGING__BASE_LOG_FOLDER` · `REPLAY_RUN_ID` · `REPLAY_FIRST_CUTOFF_UTC` · `REPLAY_INTERVAL_HOURS` · `AWS_ENDPOINT_URL_S3` · `AWS_DEFAULT_REGION` · `MODEL_BUCKET` · `AWS_ACCESS_KEY_ID` · `AWS_SECRET_ACCESS_KEY` |
| 호출 | `__TASK_IMAGE__` · `team5-dockerhub` · `airflow-config` · `airflow-training` · `airflow-model-access` · `airflow-dag` · `airflow-shared` |
| 기능 | `Pod/airflow-close-day`의 클러스터 리소스 구성을 정의한다. |
