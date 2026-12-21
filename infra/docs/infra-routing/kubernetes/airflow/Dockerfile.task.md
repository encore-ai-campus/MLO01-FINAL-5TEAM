# kubernetes/airflow/Dockerfile.task

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile.task](../../../../srcs/kubernetes/airflow/Dockerfile.task) |
| 시그니처 | `FROM` · `USER` · `RUN` · `WORKDIR` · `ENV` · `COPY` |
| 파라미터 | `PYTHONPATH` |
| 호출 | `airflow_runtime` · `apt-get` · `mlops/replay_clock.py` · `mlops/replay_daily.py` · `ml/retraining/steps.py` · `ml/retraining/targets.json` · `data-pipeline/reco/__init__.py` · `data-pipeline/reco/replay_redis.py` · `data-pipeline/reco/replay_resume.py` · `data-pipeline/data06/redis_connection.py` · `ssh` |
| 기능 | airflow의 서비스 또는 컨테이너 이미지의 빌드·실행 구성을 정의한다. |
