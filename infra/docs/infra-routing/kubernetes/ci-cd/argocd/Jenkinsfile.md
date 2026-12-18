# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/CD 후보 처리` · `stage/CI 후보 및 dev 커밋 확인` · `stage/Argo CD 서비스 동기화` |
| 파라미터 | CANDIDATE_JSON, REDEPLOY_SERVICE, CD_REDEPLOY_ENABLED, CD_APPLY_ENABLED, CD_RECHECK_ENABLED, CD_PENDING_SOURCE_BUILD, CD_DISCORD_APPROVAL_ENABLED, CD_TUNNEL_WINDOW, CD_DISCORD_GUILD_ID, CD_DISCORD_CHANNEL_ID, CD_DISCORD_APPROVER_IDS, CD_DISCORD_ENABLED, team5-cd-discord-webhook, BUILD_NUMBER |
| 호출 | recovery.py redeploy, release.py, pending_cd.py take·prepare·approval·verify·save, discord_approval.py, success.py preflight, rollout.py, success.py cd, notify_cd.py |
| 기능 | CI 후보, 관리자 재배포, 예약 실행을 구분한다. 변경 전 대기만 볼륨에 보관하고, 예약 실행은 저장한 후보와 현재 dev, 계획 및 승인 상태를 대조한다. 배포 검증 성공 시에만 배포 이력을 갱신한다. |
