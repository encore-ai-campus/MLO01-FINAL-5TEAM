# GitOps 설정 검토 잡

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../../srcs/kubernetes/ci-cd/argocd/config-review/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/GitOps 설정 검사` · `stage/설정 승인 및 재검증` · `fetchReviewRefs()` |
| 파라미터 | `CD_DISCORD_APPROVAL_ENABLED` |
| 호출 | `checkout` · `git fetch` · `withCredentials` · `archiveArtifacts` · `sh` |
| 기능 | 엔코아 dev에서 읽기 전용으로 설정을 검사한다. 승인 후 다시 조회하고 검토 증빙만 보관한다. |
