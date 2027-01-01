#!/bin/sh
set -eu
suite=infra/srcs/kubernetes/ci-cd/backend/run-api-tests.sh
# Local fixtures and loopback HTTP only. Kafka compatibility needs its own broker.
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
if [ "${1-}" = --core ]; then
    COMPAT_TEST_LOCAL=1 sh "$suite" test_auth test_request_bundle test_ranking_selection \
        test_compatibility.RecommendationCompatibility test_overload_protection test_chat_conditions
    export CONVERSION_TEST_DSN=postgresql://conversion_ci:conversion-ci-only@127.0.0.1:5432/conversion_ci
    exec sh "$suite" --postgres test_conversion_bundle test_conversion_pg_coupon
fi
PYTHONPATH=web/recommendation_api:web/preview323 python -B -m unittest test_daily323
COMPAT_TEST_LOCAL=1 sh "$suite" test_common_online_features test_ranking_selection test_fallback_popularity \
    test_auth test_bundle_storage test_request_bundle test_paired_selection \
    test_compatibility.FallbackCompatibility test_compatibility.RecommendationCompatibility \
    test_overload_protection test_detail_recommendations.DetailRecommendationTests \
    test_home_exploration test_home_exploration_ranking \
    test_chat_conditions test_chat_turn test_chat_state \
    test_online_features test_recommendation_input_parity test_recommendation_repairs \
    test_redis_failover test_replay_session test_replay_request_generator \
    test_shared_lookup_cancellation test_load_probe test_load_probe_local.ProbeReportTests \
    test_metrics_initialization test_serving_metrics test_serving_runtime \
    test_conversion_pg_failover.RetryPolicyTests
export CONVERSION_TEST_DSN=postgresql://conversion_ci:conversion-ci-only@127.0.0.1:5432/conversion_ci
sh "$suite" --postgres test_conversion_bundle test_prediction_feedback test_conversion_request_worker \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_commit_loss_and_concurrent_replays_preserve_original_prediction \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_published_marker_retries_without_republishing_feedback
case "${CI_REDIS_POD_UID:-}" in
    ''|*[!a-f0-9-]*) echo 'Expected a disposable Redis pod UID' >&2; exit 1 ;;
esac
redis="redis://:${CI_REDIS_POD_UID}@127.0.0.1:16379"
DETAIL_TEST_DSN="$CONVERSION_TEST_DSN" DETAIL_TEST_REDIS_URL="$redis/0" \
sh "$suite" --postgres test_detail_recommendations.DetailDatabaseTests test_screen_state test_conversion_pg_coupon \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_coupon_read_only_retry_and_only_one_http_claim \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_coupon_commit_loss_does_not_issue_coupon_twice
