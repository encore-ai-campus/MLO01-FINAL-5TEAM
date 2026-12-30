# 정리 Job 생성 제한

| 항목 | 내용 |
|---|---|
| 경로 | [policy.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/policy.yaml) |
| 시그니처 | ValidatingAdmissionPolicy/team5-jenkins-cleanup · ValidatingAdmissionPolicyBinding/team5-jenkins-cleanup |
| 파라미터 | admissionregistration.k8s.io/v1 |
| 호출 | jenkins-cleanup-template |
| 기능 | 정리 계정이 고정 템플릿에서 벗어나거나 보호 digest를 누락한 경우 Job 생성을 거부한다. |
