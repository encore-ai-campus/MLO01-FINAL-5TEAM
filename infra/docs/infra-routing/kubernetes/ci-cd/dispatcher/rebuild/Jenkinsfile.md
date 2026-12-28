# 수동 재빌드 잡

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../../srcs/kubernetes/ci-cd/dispatcher/rebuild/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/마지막 CI 성공 소스 선택` · `stage/격리 재빌드 및 이미지 검사` |
| 파라미터 | SERVICE, CI_REVISION, IMAGE, TARGET |
| 호출 | checkout, recovery.py rebuild, stash, podTemplate, build-image.sh, archiveArtifacts |
| 기능 | 관리자가 지정한 서비스의 CI 성공 소스를 임시 Docker에서 다시 빌드하고 검사한다. |
