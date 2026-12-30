# kubernetes/ci-cd/dispatcher/publish.sh

| 항목 | 내용 |
|---|---|
| 경로 | [publish.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/publish.sh) |
| 시그니처 | `publish.sh` |
| 파라미터 | $3 (검사한 ID), $4 (--check-only), $tested, `$1` · `$2` · `$revision` · `$#` · `$ref` · `$repo` · `$short` · `$role` · `$id` · `$actual` · `$DOCKERHUB_TOKEN` · `$DOCKERHUB_USERNAME` · `$result` · `$digest` · --verify-reuse 모드의 $3은 성공 기록의 digest이며 PULL_USER와 PULL_TOKEN을 사용한다. |
| 호출 | `set` · `exit` · `printf` · `docker` · `mktemp` · `trap` · `grep` · `echo` · `awk` |
| 기능 | 전용 워커 커밋 태그를 허용한다. 로컬 이미지 ID 및 커밋 라벨이 일치해야 게시한다. --check-only에서는 로그인하지 않는다. stdout is reserved for the receipt. Use a fresh Docker daemon for each job. --verify-reuse는 태그를 조회해 digest와 전체 커밋 라벨을 검증한다. 조회 실패나 불일치 시 게시 없이 중단한다. |
