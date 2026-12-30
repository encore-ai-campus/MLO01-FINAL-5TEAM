# Jenkins 일괄 빌드 공간 검사

| 항목 | 내용 |
|---|---|
| 경로 | [build-space.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/build-space.sh) |
| 시그니처 | `build-space.sh` · `fail` · `local_docker` · `measure` |
| 파라미터 | start, next, /var/lib/docker, available |
| 호출 | df · awk · docker info · docker builder prune · sleep |
| 기능 | 전용 디스크와 로컬 데몬을 확인하고 남은 공간을 기록한다. 첫 빌드 전에 24시간이 지난 미사용 빌드 캐시만 정리한다. |
