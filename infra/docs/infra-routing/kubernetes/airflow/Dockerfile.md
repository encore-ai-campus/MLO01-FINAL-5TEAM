# Airflow KubernetesExecutor 이미지

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../srcs/kubernetes/airflow/Dockerfile) |
| 시그니처 | 팀 서버·태스크 이미지 `seonghyeonjo2/final-project:airflow-v1` |
| 파라미터 | dev에서 빌드한 `team5/airflow-dev:0331c73`와 이미지에 포함된 Airflow 제약 파일 |
| 호출 | `pip install`, `pip check` |
| 기능 | Airflow 3.4.0과 모델 코드를 포함한 dev 이미지에 Kubernetes 공급자 10.25.0을 설치한다. |
