# kubernetes/ci-cd/frontend/browser/run.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run.sh](../../../../../../srcs/kubernetes/ci-cd/frontend/browser/run.sh) |
| 시그니처 | `compose()` · `cleanup()` |
| 파라미터 | `$0` · `$ci_dir` · `$root` · `$STOREFRONT_BROWSER_OUTPUT` · `$STOREFRONT_COMMIT` · `$project` · `$revision` · `$attempt` · `$status` · `$STOREFRONT_PUBLISH_IMAGE` · `$tested_image` · `$configuration` · `$@` |
| 호출 | `set` · `cd` · `dirname` · `pwd` · `mktemp` · `chmod` · `mkdir` · `date` · `git` · `printf` · `trap` · `awk` · `test` · `seq` · `docker` · `break` · `echo` · `exit` · `sleep` · `sh` · `compose` · `cat` · `true` |
| 기능 | The Playwright image writes diagnostics as its unprivileged browser user. |
| GitOps 전환 | GitOps 모드에서는 전달받은 Nginx 설정의 SHA-256을 대조한 후 브라우저 검사에 사용한다. |
