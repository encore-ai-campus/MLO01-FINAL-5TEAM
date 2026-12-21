# GitOps 설정 검토 잡

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../../srcs/kubernetes/ci-cd/argocd/config-review/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/승인 설정 GitOps 반영` · `stage/GitOps 설정 검사` · `stage/설정 승인 및 재검증` · `fetchReviewRefs()` |
| 파라미터 | GITOPS_READ_TOKEN · team5-gitops-main-read-https · argocd-deploy-ssh · argocd-deploy-known-hosts · CD_ARGOCD_REVIEWED_SHA256 · `CD_DISCORD_APPROVAL_ENABLED` |
| 호출 | ci.py read-review · ci.py check-controls · `checkout` · `git fetch` · `withCredentials` · `archiveArtifacts` · `sh` |
| 기능 | 설정 비교 전과 승인 후 같은 읽기 전용 Secret text를 잠시 연결한다. 읽기 전용 HTTPS 자격으로 main과 config-review를 함께 조회한다. 기존 SSH 배포 키와 검증된 호스트 키 파일을 배포 단계에 연결한다. 검토한 Argo CD 설정과 현재 파일이 일치해야 쓰기 자격을 연결한다. 엔코아 dev에서 읽기 전용으로 설정을 검사한다. 기본은 검토 전용이다. CD_CONFIG_APPLY_ENABLED 등 네 조건과 배포 승인이 있으면 config_release.py를 실행한다. |
