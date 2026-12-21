# Airflow 서버 이미지

| 항목 | 내용 |
| --- | --- |
| 경로 | [Dockerfile.control](../../../../srcs/kubernetes/airflow/Dockerfile.control) |
| 시그니처 | `FROM airflow_runtime` |
| 파라미터 | 서버 런타임, 공통 DAG 소스, `ml/retraining/targets.json` |
| 호출 | CI의 `airflow` Docker Bake 대상에서 빌드한다. |
| 기능 | 공통 정책과 품질 검사 소스를 포함하고 `T-DRIFT-01`의 필수 항목을 빌드 시 검사한다. |

<!-- routing-signature: USER -->
<!-- routing-signature: RUN -->
<!-- routing-signature: WORKDIR -->
<!-- routing-signature: ENV -->
<!-- routing-signature: COPY -->
