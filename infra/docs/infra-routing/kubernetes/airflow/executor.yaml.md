# KubernetesExecutor 태스크 파드

| 항목 | 내용 |
|---|---|
| 경로 | [executor.yaml](../../../../srcs/kubernetes/airflow/executor.yaml) |
| 시그니처 | ServiceAccount·Role·RoleBinding `airflow-scheduler`, ConfigMap `airflow-executor`의 `pod_template_file.yaml` |
| 파라미터 | `airflow-config`, `airflow-training`, `airflow-model-access`, `airflow-dag`, `recommendation-token`, `airflow-shared`, 태스크 파드의 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | 스케줄러의 KubernetesExecutor가 `base` 컨테이너에 개별 태스크의 실행 명령을 주입한다. |
| 기능 | 워커의 요청량, 공유 로그·모델 파일, S3·PostgreSQL·서빙 API 접근 설정을 전달한다. |
