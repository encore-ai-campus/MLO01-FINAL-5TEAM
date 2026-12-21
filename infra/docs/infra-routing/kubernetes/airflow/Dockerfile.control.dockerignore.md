# kubernetes/airflow/Dockerfile.control.dockerignore

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile.control.dockerignore](../../../../srcs/kubernetes/airflow/Dockerfile.control.dockerignore) |
| 시그니처 | `pattern/**` · `pattern/!mlops/` · `pattern/!ml/` · `pattern/!ml/retraining/` · `pattern/!data-pipeline/` · `pattern/!data-pipeline/data06/` · `pattern/!data-pipeline/data09/` · `pattern/!mlops/retraining_dag.py` · `pattern/!ml/retraining/airflow_tasks.py` · `pattern/!ml/retraining/quality_inputs.py` · `pattern/!ml/retraining/resource_usage.py` · `pattern/!ml/retraining/steps.py` · `pattern/!ml/retraining/targets.json` · `pattern/!ml/retraining/parquet_quality.py` · `pattern/!data-pipeline/data06/event_schema.py` · `pattern/!data-pipeline/data09/daily_quality_batch.py` · `pattern/!data-pipeline/data09/quality_gate.py` · `pattern/!data-pipeline/data09/quality_summary.py` · `pattern/!data-pipeline/data09/verify_tools.py` · `pattern/!data-pipeline/data09/events_contract.yaml` · `pattern/!data-pipeline/data09/required_event_checks.txt` · `pattern/!data-pipeline/data09/local-limits.json` |
| 파라미터 | 선언된 입력 없음 |
| 호출 | 정적으로 식별된 직접 참조 없음 |
| 기능 | airflow의 빌드 컨텍스트에 포함할 경로를 제한한다. |
