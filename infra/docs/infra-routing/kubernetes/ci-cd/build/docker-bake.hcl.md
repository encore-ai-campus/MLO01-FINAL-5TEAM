# kubernetes/ci-cd/build/docker-bake.hcl

| 항목 | 내용 |
|---|---|
| 경로 | [docker-bake.hcl](../../../../../srcs/kubernetes/ci-cd/build/docker-bake.hcl) |
| 시그니처 | `target/conversion-worker` · `variable/CI_REVISION` · `variable/CI_IMAGE_REPO` · `function/image` · `target/_common` · `target/frontend` · `target/backend` · `target/airflow-runtime` · `target/ml-base` · `target/ml` · `target/airflow` · `target/airflow-task` · `target/data-runtime` · `target/redis-consumer` · `target/spark` · `target/day-close` · `target/spark-decision` · `target/mlflow` |
| 파라미터 | `default` · `params` · `result` · `platforms` · `labels` · `inherits` · `context` · `tags` · `contexts` · `target` · `dockerfile` · `args` |
| 호출 | `_common` · `web` · `web/recommendation_api` · `infra/srcs/support/compatibility` · `.` · `mlops/deploy/airflow/Dockerfile` · `infra/srcs/kubernetes/ci-cd/ml` · `infra/srcs/kubernetes/airflow/Dockerfile.control` · `infra/srcs/kubernetes/airflow/Dockerfile.task` · `data-pipeline/data06/Dockerfile` · `infra/srcs/kubernetes/delta` · `infra/srcs/kubernetes/day-close` · `infra/srcs/kubernetes/overlays/spark-nov-full` · `mlops/deploy/mlflow` |
| 기능 | conversion-worker는 Dockerfile.worker만 사용한다. build의 서비스 또는 컨테이너 이미지의 빌드·실행 구성을 정의한다. |
