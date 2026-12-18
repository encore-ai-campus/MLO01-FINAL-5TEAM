#!/bin/sh
set -eu
suite=infra/srcs/kubernetes/ci-cd/backend/run-api-tests.sh
sh "$suite" test_common_online_features test_ranking_selection test_fallback_popularity
export CONVERSION_TEST_DSN=postgresql://conversion_ci:conversion-ci-only@127.0.0.1:5432/conversion_ci
sh "$suite" --postgres test_conversion_bundle test_prediction_feedback test_conversion_request_worker \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_commit_loss_and_concurrent_replays_preserve_original_prediction \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_published_marker_retries_without_republishing_feedback
sh "$suite" --postgres test_screen_state test_conversion_pg_coupon \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_coupon_read_only_retry_and_only_one_http_claim \
    test_conversion_pg_failover.ConversionPgFailoverTests.test_coupon_commit_loss_does_not_issue_coupon_twice
