# kubernetes/overlays/spark-nov-full/decision-patch.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [decision-patch.yaml](../../../../../srcs/kubernetes/overlays/spark-nov-full/decision-patch.yaml) |
| 시그니처 | `Deployment/spark-decision` |
| 파라미터 | `apps/v1` · `driver` · `SPARK_IMAGE` · `KAFKA_BOOTSTRAP_SERVERS` · `RUN_ID` · `ACTION_TOPIC` · `REFINED_TOPIC` · `DATA06_REPLAY_SPEED` · `DATA06_DECISION_ID_RETENTION_SECONDS` · `DATA06_STARTING_OFFSETS_JSON` · 드라이버 `requests.memory=4Gi`, `limits.memory=4Gi` · 실행기 `--executor-memory 4g`, `spark.executor.memoryOverhead=1536m` |
| 호출 | `seonghyeonjo2/final-project:spark-decision-313-483bbb95-d49cc49a@sha256:9ae893cd19eaeb1b141baace730980579af997690c4fb54f31fd5e7a3bd3cae8` · `nov-full-20261212-run` |
| 기능 | `Deployment/spark-decision`의 클러스터 리소스 구성을 정의한다. |
