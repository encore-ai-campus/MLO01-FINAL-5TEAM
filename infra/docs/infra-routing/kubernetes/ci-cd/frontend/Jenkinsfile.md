# kubernetes/ci-cd/frontend/Jenkinsfile

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/frontend/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/소스 및 설정 검사` · `stage/이미지 빌드 및 실행 검사` |
| 파라미터 | 선언된 입력 없음 |
| 호출 | `pipeline` · `options` · `skipDefaultCheckout` · `disableConcurrentBuilds` · `timeout` · `stages` · `agent` · `kubernetes` · `cloud` · `yamlFile` · `steps` · `script` · `trim` · `sh` · `substring` · `stash` · `container` · `infra/srcs/kubernetes/ci-cd/config/check.sh` · `infra/srcs/kubernetes/ci-cd/frontend/run-tests.sh` · `unstash` · `infra/srcs/kubernetes/ci-cd/dispatcher/build-image.sh` · `post` · `always` · `archiveArtifacts` |
| 기능 | `stage/소스 및 설정 검사` · `stage/이미지 빌드 및 실행 검사` 등 frontend 파이프라인 단계를 정의한다. |
