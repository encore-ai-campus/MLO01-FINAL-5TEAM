# kubernetes/ci-cd/dispatcher/pull-model-base.sh

| 항목 | 내용 |
|---|---|
| 경로 | [pull-model-base.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/pull-model-base.sh) |
| 시그니처 | `pull-model-base.sh` |
| 파라미터 | `$1` · `$digest` · `$hex` · `$#` · `$tag` · `$repo` · `$commit` · `$length` · `$PULL_TOKEN` · `$PULL_USER` |
| 호출 | `set` · `exit` · `mktemp` · `trap` · `printf` · `docker` |
| 기능 | Pull only an unchanged, digest-pinned counterpart in the trusted dev job. |
