# ci-cd/config/contracts.yaml

<!-- routing-signature: secrets/team5-dockerhub -->
<!-- routing-signature: secrets/frontend-env -->
<!-- routing-signature: secrets/backend-env -->
<!-- routing-signature: secrets/recommendation-token -->
<!-- routing-signature: secrets/delta-rustfs-credentials -->
<!-- routing-signature: secrets/airflow-metadata -->
<!-- routing-signature: secrets/airflow-login -->
<!-- routing-signature: secrets/airflow-backup-discord -->
<!-- routing-signature: secrets/airflow-model-access -->
<!-- routing-signature: secrets/mlflow-env -->
<!-- routing-signature: secrets/fallback-publisher -->
<!-- routing-signature: gitops -->
<!-- routing-signature: groups/frontend -->
<!-- routing-signature: groups/backend -->
<!-- routing-signature: groups/pipeline -->
<!-- routing-signature: groups/airflow -->

| 항목 | 내용 |
|---|---|
| 경로 | [contracts.yaml](../../../../../srcs/kubernetes/ci-cd/config/contracts.yaml) |
| 시그니처 | `secrets/frontend-toss-test` · `secrets/team5-dockerhub` |
| 파라미터 | 서비스별 ConfigMap 키, Secret 키 이름과 마운트 |
| 호출 | CI 설정 검사기 check.py |
| 기능 | Django 테스트 결제 전용 Secret은 TOSS_CLIENT_KEY와 TOSS_SECRET_KEY의 이름만 선언한다. 프론트와 백엔드의 runtime ConfigMap envFrom 참조를 검사 대상에 포함한다. GitOps의 웹 설정과 작업 템플릿 경로를 지정한다. |
