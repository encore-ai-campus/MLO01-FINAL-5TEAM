"""Explicit offline suites: never auto-discover tests that require a disposable server."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


OFFLINE = (
    'test_aws_integration_trace',
    'test_bandit_counts',
    'test_behavior_stats',
    'test_benchmark_audit',
    'test_bronze_feedback_integration.SelectedTables',
    'test_bronze_feedback_storage',
    'test_bronze_input',
    'test_checkpoint_paths',
    'test_column_name_compatibility.ReplayColumnCompatibilityTests',
    'test_compare_exploration',
    'test_day_trial_recovery',
    'test_delta_paths',
    'test_demo_bandit',
    'test_done_02510',
    'test_event_schema',
    'test_exploration_collector',
    'test_feedback_contract_atomic',
    'test_feedback_storage',
    'test_guard_contract',
    'test_home_publisher',
    'test_interest_storage',
    'test_kafka_gc_profile',
    'test_kafka_replay',
    'test_kafka_runtime.KafkaRuntimeTests',
    'test_name_vectors',
    'test_live_checkpoint',
    'test_live_recovery',
    'test_make_home_pool',
    'test_prediction_labels',
    'test_prediction_outcomes',
    'test_product_attributes',
    'test_publication_batch',
    'test_quality_audit_version',
    'test_quality_limits',
    'test_quality_summary',
    'test_recommendation_evaluation',
    'test_recommendation_metrics',
    'test_redis_apply_metrics',
    'test_redis_recovery_ready.BoundaryTests',
    'test_replay_boundaries',
    'test_replay_launch_scripts',
    'test_replay_operator_control',
    'test_replay_parquet',
    'test_replay_resume',
    'test_replay_start_guards',
    'test_session_feature_table_migration',
    'test_session_safety_ttl.SafetyConfigurationTests',
    'test_spark_memory',
    'test_training_tables',
    'test_trigger_comparison',
    'test_user_state_storage',
    'test_wire_v2_contract.WireContractTests',
)
SPARK = (
    'test_recovery_seed_contract',
    'test_recovery_storage_contract',
    'test_session_lifecycle.PersistedBatchBoundaryTests',
    'test_kafka_runtime.SparkKafkaOptionTests',
    'test_inline_decision_metadata',
    'test_wire_v2_contract.SparkWireVersionTests',
    'test_feedback_links',
    'test_backend_feedback',
    'test_bronze_feedback_integration.BronzeDeletion',
    'test_web_analysis',
)


REDIS_WORKER = 'test_redis_worker_recovery'
REDIS = (
    'test_daily_interest_recovery',
    'test_interest_publication',
    'test_online_state_contract',
    'test_redis_recovery_ready.ActualRedisReadyTests',
    'test_session_lifecycle.SessionLifecycleTests',
    'test_storage_rollback',
    'test_session_safety_ttl.ActualSafetyTTLTests',
    'test_verification_session',
)


TTL_CLASS = 'test_session_safety_ttl.ActualSafetyTTLTests'
LONG_TTL = TTL_CLASS + '.test_prediction_disabled_survives_real_six_minute_pause'


def select_tests(name):
    tests = unittest.defaultTestLoader.loadTestsFromName(name)
    if name != TTL_CLASS:
        return tests
    short = [case for case in tests if case.id() != LONG_TTL]
    if len(short) + 1 != tests.countTestCases():
        raise SystemExit('Redis long TTL test inventory changed')
    return unittest.TestSuite(short)


def prepare_redis(*, long_ttl=False):
    # These suites delete keys. Match the fresh container before exposing any test URLs.
    expected = os.environ.get('CI_DISPOSABLE_REDIS_ID')
    if not expected:
        raise SystemExit('Disposable Redis identity required')
    from redis import Redis
    with Redis(host='127.0.0.1', port=6379, socket_connect_timeout=3, socket_timeout=3) as client:
        if client.info('server')['run_id'] != expected:
            raise SystemExit('Unexpected Redis instance')
    for key in ('DATA06_REDIS_SENTINELS', 'DATA06_REDIS_SENTINEL_MASTER', 'DATA01_TEST_OUTPUT'):
        os.environ.pop(key, None)
    for group in ('DATA01', 'DATA04', 'DATA09'):
        # No DB suffix: the fixtures select DB 0, 1, 14 and 15 themselves.
        os.environ[group + '_TEST_REDIS_URL'] = 'redis://127.0.0.1:6379'
    os.environ.pop('DATA01_TEST_SIX_MINUTES', None)
    if long_ttl:
        os.environ['DATA01_TEST_SIX_MINUTES'] = '1'


def _run_redis_worker_tests():
    # Each worker registers a process-wide Prometheus histogram and binds port 9110.
    workers = unittest.defaultTestLoader.loadTestsFromName(REDIS_WORKER + '.WorkerRecoveryTests')
    if not workers.countTestCases():
        raise SystemExit('Missing Redis worker tests')
    for case in workers:
        subprocess.run([sys.executable, '-B', __file__, 'redis-worker', case.id()], check=True)


def run_selected(names):
    suite = unittest.TestSuite()
    for name in names:
        tests = select_tests(name)
        if not tests.countTestCases():
            raise SystemExit(f'No tests in {name}')
        suite.addTests(tests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or result.skipped or not result.wasSuccessful():
        raise SystemExit(f'Incomplete data pipeline tests: {sys.argv[1]}')


def main():
    groups = {'offline': OFFLINE, 'spark': SPARK, 'redis': REDIS}
    # Image checks copy only the tests, never the checkout's data06.
    root = Path('data-pipeline').resolve()
    sys.path[:0] = [str(root / 'tests'), str(root)]
    if len(sys.argv) == 3 and sys.argv[1] == 'redis-worker':
        prepare_redis()
        if not sys.argv[2].startswith(REDIS_WORKER + '.'):
            raise SystemExit('Expected a Redis worker case')
        names = (sys.argv[2],)
    elif sys.argv[1:] == ['redis-ttl']:
        prepare_redis(long_ttl=True)
        names = (LONG_TTL,)
    elif len(sys.argv) == 2 and sys.argv[1] in groups:
        names = groups[sys.argv[1]]
        if sys.argv[1] == 'redis':
            prepare_redis()
            _run_redis_worker_tests()
    else:
        raise SystemExit('Expected offline, spark, redis or redis-ttl')
    run_selected(names)


if __name__ == '__main__':
    main()
