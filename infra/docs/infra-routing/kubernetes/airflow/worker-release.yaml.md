# Airflow 학습 이미지 릴리스

| 항목 | 내용 |
| --- | --- |
| 경로 | [worker-release.yaml](../../../../srcs/kubernetes/airflow/worker-release.yaml) |
| 시그니처 | `ConfigMap/airflow-worker-release` |
| 파라미터 | `data.image`는 이미지 태그와 digest, `data.gitCommit`은 해당 이미지를 빌드한 소스 커밋이다. |
| 호출 | [kustomization.yaml](../../../../srcs/kubernetes/airflow/kustomization.yaml)가 `airflow-config`와 `airflow-executor`의 태스크 파드 템플릿에 릴리스 값을 주입한다. |
| 기능 | 공용 품질 검사, 입력 준비 및 재학습 태스크가 같은 학습 이미지와 소스 커밋을 사용하게 한다. |
