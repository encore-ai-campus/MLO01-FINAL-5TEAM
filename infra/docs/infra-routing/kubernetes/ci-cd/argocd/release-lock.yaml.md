# 배포 중 작업 생성 제한

| 항목 | 내용 |
|---|---|
| 경로 | [release-lock.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml) |
| 시그니처 | `ConfigMap · ValidatingAdmissionPolicy · ValidatingAdmissionPolicyBinding` |
| 파라미터 | default 네임스페이스의 잠금 소유자 |
| 호출 | Kubernetes에서 지정된 Job과 Airflow 태스크 파드 생성 시 평가한다. |
| 기능 | 배포 중 작업 생성을 거부한다. 이미 실행 중인 작업은 종료하지 않는다. |
