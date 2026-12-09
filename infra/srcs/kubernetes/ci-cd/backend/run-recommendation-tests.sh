#!/bin/sh
set -eu

repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../../../.." && pwd)
api_dir="$repo_root/web/recommendation_api"
if [ ! -f "$api_dir/requirements.txt" ]; then
    printf '%s\n' 'The checked-out branch must contain web/recommendation_api.' >&2
    exit 1
fi

cd "$api_dir"
export PYTHONPATH="$repo_root:$repo_root/data-pipeline:$repo_root/data-pipeline/data06"
export PYTHONDONTWRITEBYTECODE=1

venv=$(mktemp -d)
trap 'rm -r -- "$venv"' EXIT
python -m venv "$venv"
"$venv/bin/python" -m pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
"$venv/bin/python" - <<'PY'
import sys
import unittest

suite = unittest.defaultTestLoader.loadTestsFromNames([
    "test_common_online_features",
    "test_ranking_selection",
    "test_fallback_popularity",
])
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.testsRun == 0 or result.skipped:
    print(f"Recommendation CI requires tests to run without skips: "
          f"{result.testsRun} executed, {len(result.skipped)} skipped.", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(0 if result.wasSuccessful() else 1)
PY
