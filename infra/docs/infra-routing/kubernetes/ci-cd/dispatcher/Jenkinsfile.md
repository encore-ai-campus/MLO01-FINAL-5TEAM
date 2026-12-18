# 통합 CI와 배포 후보 생성

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/서비스별 소스 테스트` · `stage/<dynamic>` · `stage/선택 이미지 빌드 및 실행 검사` · `stage/게시 결과와 배포 후보 기록` |
| 파라미터 | dev 커밋, 검사 계획, 서비스별 게시 설정 |
| 호출 | 계획 수립 후 Operator 검사, 빌드·실행 검사, 게시 결과 수집과 후보 보관을 순서대로 수행한다. |
| 기능 | 검토용 SparkApplication 이미지 변경안은 별도 산출물로 보관하고 기존 배포 후보만 CD 잡에 전달한다. |
