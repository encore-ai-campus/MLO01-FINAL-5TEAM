# 정리 확인 계정의 권한

| 항목 | 내용 |
|---|---|
| 경로 | [access.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/access.yaml) |
| 시그니처 | ServiceAccount/jenkins-cleanup-check · Role/jenkins-cleanup-check · RoleBinding/jenkins-cleanup-check |
| 파라미터 | v1, rbac.authorization.k8s.io/v1, ci-cd, list pods, get cronjobs, create jobs |
| 호출 | jenkins-cleanup-check |
| 기능 | 파드 목록 조회, 지정한 템플릿 조회 및 정리 Job 생성을 허용한다. 생성 권한보다 정책과 바인딩을 먼저 설치한다. |
