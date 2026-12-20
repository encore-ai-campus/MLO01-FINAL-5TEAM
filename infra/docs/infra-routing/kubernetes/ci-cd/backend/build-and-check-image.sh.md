# kubernetes/ci-cd/backend/build-and-check-image.sh

| 항목 | 내용 |
|---|---|
| 경로 | [build-and-check-image.sh](../../../../../srcs/kubernetes/ci-cd/backend/build-and-check-image.sh) |
| 시그니처 | `cleanup()` |
| 파라미터 | `$API_COMMIT` · `$API_PUBLISH_IMAGE` · `$0` · `$ci_dir` · `$repo_root` · `$artifact_dir` · `$attempt` · `$CI_IMAGE_REPO` · `$build_tag` · `$image_id` · `$container` · `$status` |
| 호출 | `set` · `umask` · `:` · `cd` · `dirname` · `pwd` · `mktemp` · `chmod` · `mkdir` · `printf` · `trap` · `seq` · `docker` · `break` · `exit` · `sleep` · `date` · `sh` · `cat` · `true` |
| 기능 | backend의 build-and-check-image.sh 작업을 실행한다. 주요 호출은 `umask` · `:` · `cd` · `dirname` · `pwd`이다. |
