# kubernetes/airflow/Dockerfile.task.dockerignore

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile.task.dockerignore](../../../../srcs/kubernetes/airflow/Dockerfile.task.dockerignore) |
| 시그니처 | `pattern/**` · `pattern/!mlops/` · `pattern/!ml/` · `pattern/!ml/retraining/` · `pattern/!data-pipeline/` · `pattern/!data-pipeline/reco/` · `pattern/!data-pipeline/data06/` · `pattern/!mlops/replay_clock.py` · `pattern/!mlops/replay_daily.py` · `pattern/!ml/retraining/steps.py` · `pattern/!ml/retraining/targets.json` · `pattern/!data-pipeline/reco/__init__.py` · `pattern/!data-pipeline/reco/replay_redis.py` · `pattern/!data-pipeline/reco/replay_resume.py` · `pattern/!data-pipeline/data06/redis_connection.py` |
| 파라미터 | 선언된 입력 없음 |
| 호출 | 정적으로 식별된 직접 참조 없음 |
| 기능 | airflow의 빌드 컨텍스트에 포함할 경로를 제한한다. |
