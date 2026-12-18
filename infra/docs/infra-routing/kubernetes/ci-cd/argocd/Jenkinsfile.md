# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/CI 후보 및 dev 커밋 확인` · `stage/Argo CD 서비스 동기화` |
| 파라미터 | CANDIDATE_JSON, REDEPLOY_SERVICE, CD_REDEPLOY_ENABLED, CD_APPLY_ENABLED, CD_DISCORD_APPROVAL_ENABLED, CD_TUNNEL_WINDOW, CD_DISCORD_GUILD_ID, CD_DISCORD_CHANNEL_ID, CD_DISCORD_APPROVER_IDS, CD_DISCORD_ENABLED, team5-cd-discord-webhook, BUILD_NUMBER |
| 호출 | recovery.py redeploy, release.py, discord_approval.py, success.py preflight, rollout.py, success.py cd, notify_cd.py |
| 기능 | CI 후보와 관리자의 수동 재배포를 구분하고 Discord 승인을 활성화하면 승인 대상과 배포 계획을 대조한 뒤 동기화한다. 첫 변경 전 대기 코드 75는 ABORTED로 기록하고 배포 성공 이력 저장을 건너뛴다. 배포 검증 후 성공 이력을 저장하고, 설정을 켜면 종료 시 Discord에 배포·복구 결과를 보낸다. |
