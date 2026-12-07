# Airflow 서버

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/airflow/components.yaml) |
| 시그니처 | Deployment·Service `airflow`, ConfigMap `airflow-config`, `airflow-control-config`, `airflow-training` |
| 파라미터 | 전용 PostgreSQL DSN과 서버 키, 로그인 파일, 공유 PVC, DAG와 실행기 ConfigMap, 모델 입력, `MLFLOW_TRACKING_URI`(기본 `http://mlflow:5000`)와 실험 ID, 선택할 구매 전환 워커 팩토리, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `airflow db migrate` 후 `airflow api-server`, `airflow scheduler`, `airflow dag-processor` |
| 기능 | 서버 파드가 재학습·일일 백업 DAG를 파싱하고 워커에 태스크를 제출한다. 실패 알림 URL은 DAG 프로세서에서 `airflow-backup-discord`의 `url`을 읽는다. |
