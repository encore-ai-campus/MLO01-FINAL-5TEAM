# kubernetes/ci-cd/dispatcher/build-image.sh

| 항목 | 내용 |
|---|---|
| 경로 | [build-image.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/build-image.sh) |
| 시그니처 | `build-image.sh` |
| 파라미터 | `$1` · `$2` · `$3` · `$attempt` · `$target` · `$revision` · `$tag` · `$ci` · `$PULL_TOKEN` · `$PULL_USER` · `$CI_IMAGE_REPO` |
| 호출 | `set` · `seq` · `docker` · `break` · `echo` · `exit` · `sleep` · `sh` · `mktemp` · `trap` · `printf` |
| 기능 | dispatcher의 build-image.sh 작업을 실행한다. 주요 호출은 `seq` · `docker` · `sleep` · `sh` · `mktemp`이다. |
