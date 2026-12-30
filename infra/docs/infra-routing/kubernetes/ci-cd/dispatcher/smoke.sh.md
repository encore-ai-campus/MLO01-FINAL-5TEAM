# kubernetes/ci-cd/dispatcher/smoke.sh

| 항목 | 내용 |
|---|---|
| 경로 | [smoke.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/smoke.sh) |
| 시그니처 | `run_python()` |
| 파라미터 | `$1` · `$2` · `$3` · `$image` · `$id` · `$actual` · `$revision` · `$target` · `$feedback_help` · `$PWD` · `$dags` · `$@` |
| 호출 | `sh worker-image.sh` · `sh redis-tests.sh` · `dirname` · `mktemp` · `tar` · `trap` · `rm` · `python3 data_checks.py spark` · `set` · `docker` · `echo` · `exit` · `run_python` · `printf` |
| 기능 | Consumer 인계와 웹 결제 파일을 이미지에서 검사한다. 프론트와 구매 전환의 빌드된 이미지 ID로 워커 파일을 비교한다. Redis 이미지의 redis_kafka.py, replay_policy.py, stream.py와 redis_recovery_ready.py를 소스와 대조하고 기본·복구 그룹명을 확인한다. Redis 컨슈머 런타임 확인 후 같은 이미지 ID로 전용 Redis 검사를 호출한다. Spark 이미지에 검사 파일만 전달하고 내장 코드로 격리된 Spark·Delta 시험을 실행한다. Redis·Delta 실행 파일과 빌드 입력을 LF 기준으로 대조한다. 전용 이미지에서 워커 모듈과 명령줄 도움말을 확인한다. Always run the verified image ID, without access to external services. |

일 배치 이미지의 실행 코드 6개를 소스와 대조하고 모듈 로딩과 SHA-256 목록을 검증한다.
