# 일괄 빌드 공간 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_build_space.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_build_space.py) |
| 시그니처 | `class DockerStorage` · `class BuildSpace(unittest.TestCase)` · `def BuildSpace.probe(self, phase='start', *, free='30 30', failure='none', **storage)` · `def BuildSpace.test_start_maintains_old_cache_only(self)` · `def BuildSpace.test_pressure_rechecks_before_continuing(self)` · `def BuildSpace.test_next_threshold(self)` · `def BuildSpace.test_insufficient_after_cleanup(self)` · `def BuildSpace.test_invalid_environment_never_prunes(self)` · `def BuildSpace.test_prune_errors_stop_build(self)` · `def BuildSpace.test_batch_only_before_credentials_and_build(self)` |
| 파라미터 | phase, free, failure · storage에서 marker, mount, daemon, capacity를 지정 |
| 호출 | DockerStorage · subprocess.run · tempfile.TemporaryDirectory · build-space.sh · Jenkinsfile |
| 기능 | 모의 Docker와 df로 캐시 정리 및 중단 조건, 빌드 전 호출 순서를 확인한다. |

<!-- routing-signature: def BuildSpace.probe(self, phase=..., *, free=..., failure=..., **storage) -->
