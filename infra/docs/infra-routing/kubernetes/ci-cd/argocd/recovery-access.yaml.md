# ConfigMap 복구 전용 접근 권한

| 항목 | 내용 |
|---|---|
| 경로 | [recovery-access.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/recovery-access.yaml) |
| 시그니처 | `ServiceAccount/team5-cm-recovery` · `Role/team5-cm-recovery` · `RoleBinding/team5-cm-recovery` · `ValidatingAdmissionPolicy/team5-cm-recovery` · `ValidatingAdmissionPolicyBinding/team5-cm-recovery` |
| 파라미터 | ci-cd의 team5-cm-recovery, default의 team5-release-lock, frontend, backend, cloudflared |
| 호출 | RoleBinding이 ServiceAccount에 Role을 연결한다. ValidatingAdmissionPolicyBinding은 해당 계정의 ConfigMap 생성 및 변경을 검사한다. |
| 기능 | 버전별 ConfigMap 생성, 잠금 변경과 배포 참조 조회를 제한한다. Secret과 파드 실행 권한은 부여하지 않는다. |
