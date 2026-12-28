# kubernetes/ci-cd/backend/check-model-http.sh

| 항목 | 내용 |
|---|---|
| 경로 | [check-model-http.sh](../../../../../srcs/kubernetes/ci-cd/backend/check-model-http.sh) |
| 시그니처 | `cleanup()` |
| 파라미터 | `$0` · `$1` · `$2` · `$here` · `$postgres` · `$pg` · `$redis` · `$cache` · `$n` · `$sql` · `$dsn` · `$api` · `$tmp` · `$server` · `$cases` · `$result` · `$id` |
| 호출 | `set` · `dirname` · `test` · `mktemp` · `trap` · `docker` · `seq` · `grep` · `break` · `echo` · `exit` · `sleep` · `mkdir` · `printf` · `cp` · `chmod` · `cd` · `true` · `continue` · `rm` |
| 기능 | All three containers share just the loopback interface of this disposable PostgreSQL. |
