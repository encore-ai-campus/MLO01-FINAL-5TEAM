# Jenkins 배포 단계

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) |
| 시그니처 | `pipeline` |
| 파라미터 | CANDIDATE_JSON, CD_APPLY_ENABLED, BUILD_NUMBER |
| 호출 | release.py, success.py preflight, rollout.py, success.py cd |
| 기능 | 배포 전 기록 저장소를 확인하고 검증을 마친 후 서비스별 배포 성공 기록을 저장한다. |
