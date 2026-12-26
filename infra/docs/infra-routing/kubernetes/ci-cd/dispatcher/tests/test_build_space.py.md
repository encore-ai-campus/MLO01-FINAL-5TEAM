# 일괄 빌드 공간 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_build_space.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_build_space.py) |
| 시그니처 | `BuildSpace.probe` · `BuildSpace.test_start_maintains_old_cache_only` · `BuildSpace.test_pressure_rechecks_before_continuing` · `BuildSpace.test_next_threshold` · `BuildSpace.test_insufficient_after_cleanup` · `BuildSpace.test_invalid_environment_never_prunes` · `BuildSpace.test_prune_errors_stop_build` · `BuildSpace.test_batch_only_before_credentials_and_build` |
| 파라미터 | phase, free, marker, mount, daemon, capacity, failure |
| 호출 | subprocess.run · tempfile.TemporaryDirectory · build-space.sh · Jenkinsfile |
| 기능 | 모의 Docker와 df로 캐시 정리 및 중단 조건, 빌드 전 호출 순서를 확인한다. |
