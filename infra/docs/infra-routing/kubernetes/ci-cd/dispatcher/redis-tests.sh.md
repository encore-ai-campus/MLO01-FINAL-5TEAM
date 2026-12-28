# Redis 컨슈머 이미지 격리 검사

| 항목 | 내용 |
|---|---|
| 경로 | [redis-tests.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/redis-tests.sh) |
| 시그니처 | `redis-tests.sh IMAGE_ID` · `cleanup()` |
| 파라미터 | `$1` · `$image` · `$redis` · `$tmp` · `$cache` · `$instance` · `$result` · `CI_DISPOSABLE_REDIS_ID` |
| 호출 | `set` · `mktemp` · `trap` · `cleanup` · `tar` · `docker` · `redis-cli` · `seq` · `grep` · `echo` · `exit` · `sleep` · `sed` · `rm` · `python3 data_checks.py redis` |
| 기능 | 외부 연결과 디스크 저장을 끈 Redis를 생성한다. 준비 상태와 실행 ID를 확인하고 검사 파일만 전달해 컨슈머 이미지의 처리·복구·세션 만료 시험을 실행한다. 종료 시 생성한 Redis와 임시 파일을 제거하고 실패를 전파한다. |
