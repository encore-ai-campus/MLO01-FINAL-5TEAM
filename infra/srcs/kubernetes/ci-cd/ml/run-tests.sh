#!/bin/sh
set -eu

case "$#:${1-}" in
    0:|1:--airflow-only|1:--core|1:--airflow-core) ;;
    *) echo "Usage: $0 [--airflow-only|--core|--airflow-core]" >&2; exit 2 ;;
esac

test_env=$(mktemp -d)
trap 'rm -rf -- "$test_env"' EXIT
python3 -m venv "$test_env"
"$test_env/bin/python" -m pip install --disable-pip-version-check \
    -r ml/conversion_model/requirements-training.txt \
    -r ml/requirements-trial-registry.txt \
    pandas==2.2.3 pyarrow==26.0.1 deltalake==1.7.0 PyYAML==6.0.3 \
    redis==7.4.1 'fakeredis[lua]==2.41.0' lupa==2.9

export PYTHONPATH="$PWD:$PWD/data-pipeline"
export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1

export AWS_EC2_METADATA_DISABLED=true

if [ "$#" -eq 0 ]; then
    "$test_env/bin/python" -B data-pipeline/tests/retraining/verify_retraining_export.py
    "$test_env/bin/python" -B -m unittest discover -s data-pipeline/tests/retraining
fi

"$test_env/bin/python" -B - "$@" <<'PY'
from pathlib import Path
import sys
import unittest

groups = {
    "Airflow": [
        "mlops.checks.test_replay_training",
        "mlops.checks.test_replay_export",
        "mlops.checks.test_replay_daily",
        "mlops.checks.test_replay_automation",
        "mlops.checks.test_replay_vm",
        "mlops.test_model_version_auth",
    ]
}
if "--core" in sys.argv or "--airflow-core" in sys.argv:
    groups["Airflow"] = ["mlops.checks.test_replay_training", "mlops.checks.test_replay_daily",
                         "mlops.checks.test_replay_automation"]
    if "--core" in sys.argv:
        groups["ML"] = ["ml.rec_model.tests.test_exploration", "ml.conversion_model.tests.test_small_logistic",
                        "ml.retraining.tests.test_worker_registration_boundaries"]
elif "--airflow-only" not in sys.argv:
    # This opt-in integration suite creates and drops a PostgreSQL database.
    postgres = Path("ml/rec_model/tests/test_postgres_relation_import.py")
    for root in ("rec_model", "rec_model/evaluation", "conversion_model", "retraining"):
        paths = sorted((Path("ml") / root / "tests").glob("test_*.py"))
        groups[root] = [".".join(p.with_suffix("").parts) for p in paths if p != postgres]

for name, modules in groups.items():
    print(f"Testing {name}: {len(modules)} modules", flush=True)
    suite = unittest.TestSuite()
    for module in modules:
        tests = unittest.defaultTestLoader.loadTestsFromName(module)
        if not tests.countTestCases():
            raise SystemExit(f"No tests in {module}")
        suite.addTests(tests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or not result.wasSuccessful() or result.skipped:
        raise SystemExit(f"Incomplete test suite: {name}")
PY
