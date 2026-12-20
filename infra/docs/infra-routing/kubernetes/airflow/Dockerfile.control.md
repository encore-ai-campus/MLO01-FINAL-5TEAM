# kubernetes/airflow/Dockerfile.control

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile.control](../../../../srcs/kubernetes/airflow/Dockerfile.control) |
| 시그니처 | `FROM` · `USER` · `RUN` · `WORKDIR` · `ENV` · `COPY` |
| 파라미터 | `PYTHONPATH` |
| 호출 | `airflow_runtime` · `pip` · `mlops/retraining_dag.py` · `ml/retraining/airflow_tasks.py` · `ml/retraining/quality_inputs.py` · `ml/retraining/resource_usage.py` · `ml/retraining/steps.py` · `ml/retraining/targets.json` · `ml/retraining/parquet_quality.py` · `data-pipeline/data06/event_schema.py` · `data-pipeline/data09/daily_quality_batch.py` · `data-pipeline/data09/quality_gate.py` · `data-pipeline/data09/quality_summary.py` · `data-pipeline/data09/verify_tools.py` · `data-pipeline/data09/events_contract.yaml` · `data-pipeline/data09/required_event_checks.txt` · `data-pipeline/data09/local-limits.json` · `python` |
| 기능 | airflow의 서비스 또는 컨테이너 이미지의 빌드·실행 구성을 정의한다. |
