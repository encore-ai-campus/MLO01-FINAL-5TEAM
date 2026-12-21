# MLflow 추적 서버

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/mlflow/components.yaml) |
| 시그니처 | Deployment `mlflow` 1개, ClusterIP Service `mlflow`의 HTTP 포트 5000 |
| 파라미터 | Secret `mlflow-env`의 `MLFLOW_BACKEND_STORE_URI`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`. 컨테이너 환경변수의 아티팩트 목적지, RustFS 엔드포인트, 리전, 허용 호스트. CPU 150m, 메모리 2151Mi 요청, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | 이미지의 `mlflow server`가 워커 1개로 실행되어 PostgreSQL 쓰기 주소와 RustFS S3 API를 사용한다. kubelet은 HTTP `/health`를 확인한다. |
| 기능 | Airflow 학습 워커의 실험 기록과 모델 등록 요청을 받고 모델 파일을 RustFS에 저장한다. |
