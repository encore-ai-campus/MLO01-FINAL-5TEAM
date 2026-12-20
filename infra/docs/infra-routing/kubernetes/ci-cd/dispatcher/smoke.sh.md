# kubernetes/ci-cd/dispatcher/smoke.sh

| 항목 | 내용 |
|---|---|
| 경로 | [smoke.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/smoke.sh) |
| 시그니처 | `run_python()` |
| 파라미터 | `$1` · `$2` · `$3` · `$image` · `$id` · `$actual` · `$revision` · `$target` · `$feedback_help` · `$PWD` · `$dags` · `$@` |
| 호출 | `set` · `docker` · `echo` · `exit` · `run_python` · `printf` |
| 기능 | 전용 이미지에서 워커 모듈과 명령줄 도움말을 확인한다. Always run the verified image ID, without access to external services. |
