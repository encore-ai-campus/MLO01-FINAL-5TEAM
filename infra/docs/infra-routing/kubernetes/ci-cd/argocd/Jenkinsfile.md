# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `pipeline` |
| 파라미터 | CANDIDATE_JSON, REDEPLOY_SERVICE, CD_REDEPLOY_ENABLED, CD_APPLY_ENABLED, BUILD_NUMBER |
| 호출 | recovery.py redeploy, release.py, success.py preflight, rollout.py, success.py cd |
| 기능 | CI 후보와 관리자의 수동 재배포를 구분하고 배포 검증 후 성공 이력을 저장한다. |
