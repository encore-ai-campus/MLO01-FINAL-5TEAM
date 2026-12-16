# 공통 재학습 DAG 등록

| 항목 | 내용 |
|---|---|
| 경로 | [dag.yaml](../../../../srcs/kubernetes/airflow/dag.yaml) |
| 시그니처 | ConfigMap `airflow-dag`, 항목 `common_model_retraining.py` |
| 파라미터 | `MLO_TRAINING_WORKER` |
| 호출 | `mlops.retraining_dag.configured_dag(factory_path)` |
| 기능 | 서버와 태스크 이미지에서 같은 dev 공통 DAG를 불러온다. |
