# kubernetes/ci-cd/backend/run-api-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-api-tests.sh](../../../../../srcs/kubernetes/ci-cd/backend/run-api-tests.sh) |
| 시그니처 | `run-api-tests.sh` |
| 파라미터 | `$0` · `$repo_root` · `$api_dir` · `$1` · `$CONVERSION_TEST_DSN` · `$venv` · `$require_postgres` · `$@` |
| 호출 | `set` · `cd` · `dirname` · `pwd` · `printf` · `exit` · `shift` · `:` · `mktemp` · `trap` · `python` · `<dynamic>` |
| 기능 | backend의 run-api-tests.sh 작업을 실행한다. 주요 호출은 `cd` · `dirname` · `pwd` · `shift` · `:`이다. |
