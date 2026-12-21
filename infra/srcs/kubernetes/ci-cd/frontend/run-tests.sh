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
"$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
    test_storefront_ci.StorefrontCatalogViewTests \
    store.test_recommendations.ReplayClockSnapshotTests \
    store.test_backend_repairs.RepairBoundariesTests \
    store.test_screen_events.ScreenViewTests store.test_screen_feedback.ScreenFeedbackTests \
    store.test_storefront_display.StorefrontDisplayTests store.test_worker_drain.CartWorkerDrainTests \
    store.test_cart_and_deploy.CartAndDeployTests.test_web_session_cookie_attributes_and_db_outage_and_script_escape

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
"$py" manage.py test --verbosity 2 --testrunner=test_storefront_ci.RequiredStorefrontRunner \
    test_storefront_ci.StorefrontPostgresTests store.test_storefront_display.CartPriceSnapshotTests
