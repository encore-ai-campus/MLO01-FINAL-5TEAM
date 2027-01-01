#!/bin/sh
# The PostgreSQL pod is disposable. No host, credentials or keys from dev are used.
set -eu
cd web
export PYTHONPATH=../infra/srcs/kubernetes/ci-cd/frontend
export DJANGO_SECRET_KEY=storefront-ci-only POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=1
export POSTGRES_DB=storefront_ci POSTGRES_USER=storefront_ci POSTGRES_PASSWORD=storefront-ci-only
python -m venv .venv-storefront
py=.venv-storefront/bin/python
"$py" -m pip install --disable-pip-version-check -r requirements.txt
"$py" manage.py check
if [ "${1-}" = --core ]; then
    "$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
        test_storefront_ci.StorefrontCatalogViewTests store.test_worker_drain.CartWorkerDrainTests \
        store.test_purchase_policy.PurchasePolicyTests store.test_view_ack
else
# Optional pixel tests require numpy/Pillow. Failover needs two disposable database servers.
# No database or Redis. Select classes explicitly in mixed integration modules.
"$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
    test_storefront_ci.StorefrontCatalogViewTests \
    store.test_cart_payment_label store.test_payment_labels store.test_shop_renewal store.test_view_rotation \
    store.test_behavior_failure_log store.test_view_ack store.test_view_delivery \
    store.test_product_photos store.test_receipt_recommendations store.test_category_cache.CategoryLoadTests \
    store.test_photo_search store.test_photo_followup store.test_photo_dialog_contract \
    store.test_photo_accent.AccentSearchTests.test_explicit_roles \
    store.test_photo_accent.AccentSearchTests.test_continuation \
    store.test_photo_accent.AccentSearchTests.test_reject_ambiguous_or_repeated \
    store.test_photo_shade.ShadeTests.test_refine_by_shade \
    store.test_photo_shade.ShadeTests.test_switch_to_black \
    store.test_cart_history store.test_cart_and_deploy \
    store.test_product_display.CategoryDisplayTests \
    store.test_purchase_policy.PurchasePolicyTests store.test_purchase_policy.StoreScopeContextTests \
    store.test_recommendations.RecommendationProxyTests store.test_recommendations.HomePopularityProxyTests \
    store.test_recommendations.ReplayClockSnapshotTests \
    store.test_backend_repairs.RepairBoundariesTests \
    store.test_screen_events.ScreenViewTests store.test_screen_feedback.ScreenFeedbackTests \
    store.test_storefront_display.StorefrontDisplayTests store.test_worker_drain.CartWorkerDrainTests

fi

case "${CI_REDIS_POD_UID:-}" in
    ''|*[!a-f0-9-]*) echo 'Expected a disposable Redis pod UID' >&2; exit 1 ;;
esac
redis="redis://:${CI_REDIS_POD_UID}@127.0.0.1:16379"
export DJANGO_REPAIR_REDIS_URL="$redis/1"
export CART_RESTORE_TEST_REDIS_URL="$redis/2"
export REPLAY_CLOCK_TEST_REDIS_URL="$redis/3"
export POSTGRES_PORT=5432
"$py" - <<'PY'
import os
import time
import psycopg

for attempt in range(30):
    try:
        psycopg.connect(host="127.0.0.1", port=5432, dbname=os.environ["POSTGRES_DB"],
                        user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                        connect_timeout=2).close()
        break
    except psycopg.OperationalError:
        if attempt == 29:
            raise
        time.sleep(2)
PY
if [ "${1-}" = --core ]; then
    exec "$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
        test_storefront_ci.StorefrontPostgresTests store.test_toss_checkout store.test_coupon_wallet
fi
"$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
    test_storefront_ci.StorefrontPostgresTests store.test_storefront_display.CartPriceSnapshotTests \
    store.test_category_cache.CategoryMenuTests \
    store.test_accounts store.test_catalog_cache store.test_screen_reflection \
    store.test_toss_checkout store.test_coupon_wallet \
    store.test_backend_repairs.CatalogCacheRepairTests store.test_backend_repairs.CartDatabaseRepairTests \
    store.test_product_display.ProductDisplayDatabaseTests store.test_product_display.DetailRecommendationProxyTests \
    store.test_purchase_policy.PurchasePostgresIdempotencyTests store.test_projection_lock.ProjectionLockTests \
    store.test_backend_repairs.PurchaseRetryRepairTests store.test_projection_lock.RestoreAtomicRedisTests \
    store.test_recommendations.ReplayClockRedisIntegrationTests
