"""Explicit offline suites: never auto-discover tests that require a disposable server."""
from pathlib import Path
import sys
import unittest


OFFLINE = (
    'test_bandit_counts',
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
    'test_interest_storage',
    'test_kafka_replay',
    'test_kafka_runtime.KafkaRuntimeTests',
    'test_prediction_labels',
    'test_prediction_outcomes',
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


def main():
    if sys.argv[1:] not in (['offline'], ['spark']):
        raise SystemExit('Expected offline or spark')
    spark = sys.argv[1] == 'spark'
    # In the Spark container only the tests are copied, never the checkout's data06.
    root = Path('data-pipeline').resolve()
    sys.path[:0] = [str(root / 'tests'), str(root)]
    suite = unittest.TestSuite()
    for name in SPARK if spark else OFFLINE:
        tests = unittest.defaultTestLoader.loadTestsFromName(name)
        if not tests.countTestCases():
            raise SystemExit(f'No tests in {name}')
        suite.addTests(tests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or result.skipped or not result.wasSuccessful():
        raise SystemExit(f'Incomplete data pipeline tests: {sys.argv[1]}')


if __name__ == '__main__':
    main()
