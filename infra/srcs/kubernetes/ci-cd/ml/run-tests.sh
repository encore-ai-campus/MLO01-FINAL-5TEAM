#!/bin/sh
set -eu

test_env=$(mktemp -d)
trap 'rm -rf -- "$test_env"' EXIT
python3 -m venv "$test_env"
"$test_env/bin/python" -m pip install --disable-pip-version-check \
    -r ml/conversion_model/requirements-training.txt

export PYTHONPATH="$PWD:$PWD/data-pipeline"
export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1

"$test_env/bin/python" -B -m unittest -v \
    ml.rec_model.tests.test_recommendation_ranking \
    ml.rec_model.tests.test_serving_selection \
    ml.rec_model.tests.test_ranking_training \
    ml.conversion_model.tests.test_sequence_inputs \
    ml.conversion_model.tests.test_small_logistic
