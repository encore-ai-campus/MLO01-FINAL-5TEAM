# 선택적 CI와 배포 후보 생성

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/서비스별 소스 테스트` · `stage/<dynamic>` · `stage/선택 이미지 빌드 및 실행 검사` · `stage/<dynamic>` · `stage/게시 결과와 배포 후보 기록` |
| 파라미터 | CD_CARRY_JSON, FULL_REBUILD, CI_PUBLISH_ENABLED, CD_TRIGGER_ENABLED, CI_REVISION, BUILD_NUMBER |
| 호출 | ci.py plan --carry·collect, operator_ci.py, success.py ci, team5-cd, notify_ci.py |
| 기능 | 기존 dev 폴링에 더해 신뢰된 team5-cd가 넘긴 보존 대상을 받아 테스트한다. 같은 커밋에서 검증된 digest는 새로 게시하지 않으며 최종 후보를 CD에 전달한다. |
