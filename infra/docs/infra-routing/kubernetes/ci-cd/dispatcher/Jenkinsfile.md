# 선택적 CI와 배포 후보 생성

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/서비스별 소스 테스트` · `stage/<dynamic>` · `stage/선택 이미지 빌드 및 실행 검사` · `stage/게시 결과와 배포 후보 기록` |
| 파라미터 | CI_PUBLISH_ENABLED, CD_TRIGGER_ENABLED, BUILD_NUMBER, CI_REVISION |
| 호출 | ci.py, operator_ci.py, success.py ci, team5-cd |
| 기능 | 검사와 이미지 게시 후 서비스별 CI 성공 기록을 저장하고 조건에 따라 배포 후보를 CD 잡에 전달한다. |
