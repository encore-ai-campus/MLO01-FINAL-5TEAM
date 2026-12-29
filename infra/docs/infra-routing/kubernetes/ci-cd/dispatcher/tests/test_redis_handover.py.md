# kubernetes/ci-cd/dispatcher/tests/test_redis_handover.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_redis_handover.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_redis_handover.py) |
| 시그니처 | `def maps()` · `def active_job()` · `def readback(snapshot, check)` · `class RedisHandover(unittest.TestCase)` · `def RedisHandover.setUp(self)` · `def RedisHandover.test_explicit_run_and_all_original_hashes(self)` · `def RedisHandover.test_wrong_group_or_redirected_imports(self)` · `def RedisHandover.test_observed_hash_never_authorizes(self)` · `def RedisHandover.test_preflight_blocks_missing_lock_or_active_recovery(self)` · `def RedisHandover.test_preflight_rejects_stale_or_missing_member_evidence(self)` · `def RedisHandover.test_activation_requires_same_offsets_and_history(self)` · `def RedisHandover.test_runtime_paths_are_read_only_and_lf_normalized(self)` · `def RedisHandover.test_activation_cli_cannot_bypass_evidence(self)` · `def RedisHandover.test_consumer_entrypoint_shadow_is_blocking(self)` · `def RedisHandover.test_cli_requires_an_unchanged_manual_application(self)` · `def RedisHandover.test_cli_requires_an_unchanged_manual_application.invoke()` · `def RedisHandover.test_source_checks_include_image_entrypoints(self)` |
| 파라미터 | `self` · `snapshot` · `check` |
| 호출 | `cut.main` · `code.redis_mode` · `stream_probe.redis_files` · `check.inputs` · `check.preflight` · `check.activation` |
| 기능 | 합성 Job, ConfigMap, 소비 위치와 파드별 코드 증빙으로 최초 동기화 및 승인 누락 시 차단 동작을 검사한다. |
