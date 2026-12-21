# 선택적 CI와 배포 후보 생성

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/CI 성공 기록 볼륨 확인` · `stage/서비스별 소스 테스트` · `stage/<dynamic>` · `stage/선택 이미지 빌드 및 실행 검사` · `stage/게시 결과와 배포 후보 기록` |
| 파라미터 | CI_PUBLISH_ENABLED, CD_TRIGGER_ENABLED, BUILD_NUMBER, CI_REVISION, CI_DISCORD_ENABLED, team5-ci-discord-webhook |
| 호출 | ci.py, operator_ci.py, ci-success-agent.yaml, success.py ci-preflight, success.py ci, team5-cd, notify_ci.py |
| 기능 | 검사와 이미지 게시 후 서비스별 CI 성공 기록을 저장하고 조건에 따라 배포 후보를 CD 잡에 전달한다. 신뢰된 dev 잡에서 알림을 켜면 종료 시 CI 결과를 한 번 요약한다. 게시 전과 결과 수집 단계에서 CI 전용 에이전트를 사용하며, 성공 기록 PVC 마운트를 먼저 확인한다. |
