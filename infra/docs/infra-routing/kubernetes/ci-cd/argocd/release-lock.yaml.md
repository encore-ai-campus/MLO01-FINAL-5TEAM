# 배포 중 작업 생성·재개 제한

| 항목 | 내용 |
|---|---|
| 경로 | [release-lock.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml) |
| 시그니처 | `ConfigMap/team5-release-lock` · `ValidatingAdmissionPolicy/team5-release-lock` · `ValidatingAdmissionPolicyBinding/team5-release-lock` · `ValidatingAdmissionPolicy/team5-release-lock-redis` · `ValidatingAdmissionPolicyBinding/team5-release-lock-redis` · `ValidatingAdmissionPolicy/team5-release-lock-airflow` · `ValidatingAdmissionPolicyBinding/team5-release-lock-airflow` |
| 파라미터 | default의 team5-release-lock ConfigMap, 잠금 형식 owner, 서비스와 공유 작업 슬롯 |
| 호출 | Kubernetes가 재생·일 마감 및 Redis 복구 Job의 CREATE·UPDATE와 Airflow 태스크 파드의 CREATE를 평가한다. |
| 기능 | 해당 잠금이 있으면 신규 작업 생성을 거부한다. pipeline·redis 잠금에서는 중지된 관련 Job의 재개, 이름 접두사·앱 라벨 변경도 차단한다. 작업 중지와 상태 갱신은 유지한다. |
