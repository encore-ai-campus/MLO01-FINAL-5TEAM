#!/bin/sh
set -eu

repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../../../.." && pwd)
api_dir="$repo_root/web/recommendation_api"
if [ ! -f "$api_dir/requirements.txt" ]; then
    printf '%s\n' 'The checked-out branch must contain web/recommendation_api.' >&2
    exit 1
fi

require_postgres=no
if [ "${1:-}" = '--postgres' ]; then
    require_postgres=yes
    shift
    : "${CONVERSION_TEST_DSN:?A disposable PostgreSQL database is required for conversion CI}"
    # main.py reads this file at import time. Conversion CI supplies its own fixture.
    printf '%s\n' 'conversion-ci-only-token' > /run/secrets/recommendation_token
fi

cd "$api_dir"
export PYTHONPATH="$repo_root:$repo_root/data-pipeline:$repo_root/data-pipeline/data06"
export PYTHONDONTWRITEBYTECODE=1

venv=$(mktemp -d)
trap 'rm -r -- "$venv"' EXIT
python -m venv "$venv"
"$venv/bin/python" -m pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
"$venv/bin/python" - "$require_postgres" "$@" <<'PY'
import os
import sys
import time
import unittest

if sys.argv[1] == "yes":
    import psycopg

    for attempt in range(30):
        try:
            with psycopg.connect(os.environ["CONVERSION_TEST_DSN"], connect_timeout=2) as conn:
                conn.execute("SELECT 1")
        except psycopg.OperationalError:
            if attempt == 29:
                raise
            time.sleep(1)
        else:
            break
    print("Disposable PostgreSQL is accepting authenticated connections.", flush=True)

suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.testsRun == 0 or result.skipped:
    print(f"API CI requires tests to run without skips: "
          f"{result.testsRun} executed, {len(result.skipped)} skipped.", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(0 if result.wasSuccessful() else 1)
PY
