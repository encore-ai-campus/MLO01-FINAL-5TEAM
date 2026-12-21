# GitOps 설정 검토 잡

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../../srcs/kubernetes/ci-cd/argocd/config-review/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/승인 설정 GitOps 반영` · `stage/GitOps 설정 검사` · `stage/설정 승인 및 재검증` · `fetchReviewRefs()` |
| 파라미터 | `CD_ARGOCD_REVIEWED_SHA256`, `ARGO_SSH_USER`, `ARGO_SSH_KEY`, `ARGO_SSH_HOST_KEYS`, `CD_DISCORD_APPROVAL_ENABLED` |
| 호출 | `dispatcher/ci.py check-controls` · `sshUserPrivateKey`(`argocd-deploy-ssh`) · `file`(`argocd-deploy-known-hosts`) · `checkout` · `git fetch` · `withCredentials` · `archiveArtifacts` · `sh` |
| 기능 | 승인된 설정을 반영할 때 쓰기 자격 증명 연결 전에 제어 파일 세 개의 검토 지문을 확인한다. 엔코아 dev에서 읽기 전용으로 설정을 검사한다. 기본은 검토 전용이다. CD_CONFIG_APPLY_ENABLED 등 네 조건과 배포 승인이 있으면 config_release.py를 실행한다. |
