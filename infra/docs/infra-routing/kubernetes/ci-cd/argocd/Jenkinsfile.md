# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `def notifyCDResult()` · `def baselineCD()` · `def releaseSSH()` · `pipeline` · `stage/Argo CD 서비스 동기화` |
| 파라미터 | partial.json · BASELINE_CD · CD_TRIGGER_ENABLED · argocd-deploy-ssh · argocd-deploy-known-hosts · CD_ARGOCD_REVIEWED_SHA256 · CD_GITOPS_ENABLED, CD_SPARK_PROFILE, GITOPS_TOKEN, CANDIDATE_JSON, REDEPLOY_SERVICE, CD_APPLY_ENABLED, CD_RECHECK_ENABLED, CD_PENDING_SOURCE_BUILD, CD_MANAGE_PENDING, CD_DISCORD_APPROVAL_ENABLED, CD_CARRY_JSON, CD_DISCORD_ENABLED, BUILD_NUMBER |
| 호출 | unstable · argocd/baseline.py · ci.py check-controls · pending_cd.py register·take·prepare·approval·rejected·verify·save·finish, release.py, discord_approval.py, success.py preflight·cd, rollout.py, notify_cd.py, team5-ci |
| 기능 | Discord 승인 전에 recovery_review.py로 읽기 전용 검토 자료를 만든다. 예약 재검사에 배포 대상이 없거나 최신 dev 검증 또는 원본 설정 검토를 기다리면 NOT_BUILT로 표시한다. 부분 완료는 UNSTABLE로 표시한다. 일부 서비스만 완료되면 남은 대상을 보관하고 UNSTABLE로 표시한다. 관리자는 CD 트리거와 실제 반영을 모두 끈 상태에서 web-preview로 프론트·백엔드만 대조한 뒤 보고서의 approval 값을 입력한다. 복구 권한도 제어 파일 검토 대상이다. CD를 끈 관리자의 BASELINE_CD 입력은 기준 조회 또는 최초 기록 후 종료한다. 실제 반영은 Discord 승인이 켜져 있어야 한다. 거절·만료 시 쓰기 자격 증명에 접근하기 전에 중단한다. 기존 SSH 배포 키와 검증된 호스트 키 파일을 배포 단계에 연결한다. GitOps 후보의 Argo CD 설정 검토값이 다르면 승인 요청 전에 대기하고 쓰기 자격 연결 전 다시 확인한다. 예약 검사에서 대기 기록이 없으면 GitOps 모드에서 CI 성공 기록의 존재를 확인한다. 신뢰된 CI 후보를 CD 볼륨에 먼저 등록한다. 예약 실행은 후보를 보존하며 읽고 최신 dev CI가 필요하면 team5-ci를 비동기로 호출한다. 실제 적용과 CD 성공 기록이 모두 끝난 후 완료 처리한다. 예약 실행은 에이전트 할당 전에 적용·재검사 플래그를 확인한다. 관리자 전용 manual-preview와 확인 해시는 두 CD 플래그가 꺼진 경우에만 허용한다. |
| GitOps 전환 | 신뢰된 CD 잡에서 원본 보호 정책을 포함한 제어 파일 4개의 검토 해시를 확인한다. |
