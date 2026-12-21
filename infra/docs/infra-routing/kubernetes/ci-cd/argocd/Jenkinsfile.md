# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/Argo CD 서비스 동기화` |
| 파라미터 | `CD_ARGOCD_REVIEWED_SHA256`, `ARGO_SSH_USER`, `ARGO_SSH_KEY`, `ARGO_SSH_HOST_KEYS`, CD_GITOPS_ENABLED, CD_SPARK_PROFILE, GITOPS_TOKEN, CANDIDATE_JSON, REDEPLOY_SERVICE, CD_APPLY_ENABLED, CD_RECHECK_ENABLED, CD_PENDING_SOURCE_BUILD, CD_MANAGE_PENDING, CD_DISCORD_APPROVAL_ENABLED, CD_CARRY_JSON, CD_DISCORD_ENABLED, BUILD_NUMBER |
| 호출 | `dispatcher/ci.py check-controls` · `sshUserPrivateKey`(`argocd-deploy-ssh`) · `file`(`argocd-deploy-known-hosts`) · pending_cd.py register·take·prepare·approval·rejected·verify·save·finish, release.py, discord_approval.py, success.py preflight·cd, rollout.py, notify_cd.py, team5-ci |
| 기능 | GitOps 적용 시 대기 등록 후 승인 요청 전과 쓰기 자격 증명 연결 전에 제어 파일 세 개의 검토 지문을 확인한다. 미검토 후보는 대기로 유지한다. 예약 검사에서 대기 기록이 없으면 GitOps 모드에서 CI 성공 기록의 존재를 확인한다. 신뢰된 CI 후보를 CD 볼륨에 먼저 등록한다. 예약 실행은 후보를 보존하며 읽고 최신 dev CI가 필요하면 team5-ci를 비동기로 호출한다. 실제 적용과 CD 성공 기록이 모두 끝난 후 완료 처리한다. |
