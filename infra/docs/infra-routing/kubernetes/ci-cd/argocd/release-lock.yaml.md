# 배포 중 작업 생성 제한

| 항목 | 내용 |
|---|---|
| 경로 | [release-lock.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml) |
| 시그니처 | `ConfigMap/team5-release-lock` · `ValidatingAdmissionPolicy/team5-release-lock` · `ValidatingAdmissionPolicyBinding/team5-release-lock` · `ValidatingAdmissionPolicy/team5-release-lock-redis` · `ValidatingAdmissionPolicyBinding/team5-release-lock-redis` · `ValidatingAdmissionPolicy/team5-release-lock-airflow` · `ValidatingAdmissionPolicyBinding/team5-release-lock-airflow` |
| 파라미터 | default의 team5-release-lock ConfigMap, 잠금 형식 owner, 서비스와 공유 작업 슬롯 |
| 호출 | Kubernetes가 재생·일 마감 Job, Redis 복구 Job, Airflow 태스크 파드의 CREATE 요청을 평가한다. |
| 기능 | pipeline, redis, airflow 중 해당하는 슬롯이 사용 중이면 지정된 신규 작업 생성을 거부한다. |
