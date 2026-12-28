# kubernetes/ci-cd/backend/check-model-compatibility.sh

| 항목 | 내용 |
|---|---|
| 경로 | [check-model-compatibility.sh](../../../../../srcs/kubernetes/ci-cd/backend/check-model-compatibility.sh) |
| 시그니처 | `image_id()` · `run()` |
| 파라미터 | `$1` · `$2` · `$#` · `$0` · `$here` · `$api` · `$ml` · `$@` · `$case_file` · `$verifier` · `$ref` · `$id` |
| 호출 | `set` · `image_id` · `shift` · `exit` · `dirname` · `test` · `cat` · `mktemp` · `trap` · `printf` · `run` · `sh` · `docker` |
| 기능 | Both IDs must already exist on this agent. Never mount the checkout into either image. |
