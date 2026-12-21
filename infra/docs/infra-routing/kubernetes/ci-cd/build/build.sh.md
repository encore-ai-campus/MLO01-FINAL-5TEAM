# kubernetes/ci-cd/build/build.sh

| 항목 | 내용 |
|---|---|
| 경로 | [build.sh](../../../../../srcs/kubernetes/ci-cd/build/build.sh) |
| 시그니처 | `usage()` |
| 파라미터 | `$#` · `$1` · `$2` · `$CI_REVISION` · `$job` · `$0` · `$mode` · `$@` |
| 호출 | `set` · `usage` · `shift` · `do` · `done` · `cd` · `dirname` · `exec` · `echo` · `exit` |
| 기능 | conversion-worker 대상을 허용한다. The Jenkins Docker sidecars only need a POSIX shell and Docker Buildx. 정적 분석 일부 미검증. |
