# 재학습·D드라이브 백업 DAG 등록

| 항목 | 내용 |
|---|---|
| 경로 | [dag.yaml](../../../../srcs/kubernetes/airflow/dag.yaml) |
| 시그니처 | ConfigMap `airflow-dag`에 `common_model_retraining.py`와 `rustfs_d_backup_daily.py` 등록 |
| 파라미터 | 재학습의 `MLO_TRAINING_WORKER`, 백업의 수동 시험 옵션 `alert_test`, Secret `airflow-backup-ssh`와 `airflow-backup-discord` |
| 호출 | 재학습은 `configured_dag(factory_path)`, 백업은 `backup_and_verify()`에서 Windows 고정 명령을 호출. DAG 최종 실패 시 `notify_failure(context)` 호출 |
| 기능 | 서울 시각 매일 자정에 PC 백업·복원 결과를 확인하고 실패를 Discord에 전송한다. |
