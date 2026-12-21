# Airflow DAG와 학습 워커 버전

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/airflow/kustomization.yaml) |
| 시그니처 | Kustomization · airflow-dag |
| 파라미터 | 서버·실행기·워커 릴리스 명세, 재학습·재생·백업 DAG |
| 호출 | Argo CD가 Airflow 앱을 렌더링할 때 사용한다. |
| 기능 | DAG ConfigMap을 만들고 학습 이미지와 Git 커밋을 실행기 템플릿과 학습 설정에 반영한다. |
