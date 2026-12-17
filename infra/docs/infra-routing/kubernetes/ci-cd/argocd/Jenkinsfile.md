# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `Declarative Pipeline` |
| 파라미터 | 상위 CI 빌드, 배포 후보, CD_APPLY_ENABLED |
| 호출 | 후보 검증 후 허용된 CI 호출만 배포한다. |
| 기능 | 배포 결과와 복구 기록을 실행 산출물로 보관한다. |
