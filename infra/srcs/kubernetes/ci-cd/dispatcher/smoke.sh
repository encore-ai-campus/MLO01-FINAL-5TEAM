#!/bin/sh
# Always run the verified image ID, without access to external services.
set -eu
target=$1
image=$2
revision=$3
id=$(docker image inspect --format '{{.Id}}' "$image")
actual=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$id")
if [ "$actual" != "$revision" ]; then
    echo 'Image revision does not match the tested commit.' >&2
    exit 1
fi
run_python() {
    docker run --rm --network none --entrypoint python3 "$id" -B "$@"
}
case "$target" in
    frontend|conversion-worker) sh "$(dirname "$0")/worker-image.sh" "$target" "$id" ;;
esac
# Verify the exact files that legacy streaming and day-close ConfigMaps can shadow.
case "$target" in
    redis-consumer) files='data06/live_decision.py data06/live_recovery.py data06/redis_kafka.py data06/replay_policy.py data06/stream.py data06/redis_recovery_ready.py' ;;
    spark) files='data06/refined.py data06/delta_memory.py data06/feature_history.py' ;;
    day-close) files='data06/online_features/daily_interest.py data09/run.py data09/boundary_coverage.py data09/boundary_evidence.py data09/boundary_publish.py data09/online_commit.py' ;;
    *) files='' ;;
esac
for file in $files; do
    # Compare LF-normalized bytes using the same interpreter as the candidate.
    docker run --rm -i --network none --entrypoint python3 "$id" -B -c '
import pathlib, sys
source = sys.stdin.buffer.read().replace(b"\r\n", b"\n")
image = pathlib.Path("/opt", sys.argv[1]).read_bytes().replace(b"\r\n", b"\n")
if not source or source != image:
    sys.exit("Unexpected image code: " + sys.argv[1])
' "$file" < "data-pipeline/$file"
done
case "$target" in
    frontend)
        run_python -c 'import django; import store'
        for file in store/migrations/0010_test_payment_order.py store/management/commands/check_payment_schema.py; do
            docker run --rm -i --pull never --network none --entrypoint python3 "$id" -B -c '
from pathlib import Path
import sys
path = Path("/app") / sys.argv[1]
data = path.read_bytes().replace(b"\r\n", b"\n")
if not data or data != sys.stdin.buffer.read().replace(b"\r\n", b"\n"):
    sys.exit("Payment code differs from the tested source")
compile(data, str(path), "exec")
' "$file" < "web/$file"
        done
        ;;
    backend) run_python -c 'import fastapi, uvicorn' ;;
    conversion-worker)
        run_python -c 'import conversion_request_worker as w; assert w.DRAIN_DIR and callable(w.ConversionRequestWorker.control_fetch)'
        run_python /app/conversion_request_worker.py --help >/dev/null
        ;;
    redis-consumer)
        run_python /opt/data06/verify_image_runtime.py
        # Use the exact candidate's imports, never mount the host data06 sources.
        docker run --rm -i --pull never --network none --entrypoint python3 "$id" -B - \
            < data-pipeline/tests/smoke_retained_handoff.py
        run_python -c '
import os, sys
from types import SimpleNamespace
sys.path.insert(0, "/opt/data06")
from redis_kafka import group_id
args = SimpleNamespace(run_id="ci")
if "DATA06_REDIS_GROUP_ID" in os.environ:
    sys.exit("Unexpected Redis group override")
if group_id(args, None) != "ci-redis-group" or group_id(args, {"generation":"2"}) != "ci-redis-group-2":
    sys.exit("Redis group ID changed")
'
        sh "$(dirname "$0")/redis-tests.sh" "$id"
        ;;
    spark)
        # Inspect the feedback CLI without opening Kafka, storage or a streaming query.
        feedback_help=$(run_python /opt/data06/stream.py --feedback-stage ingest --help)
        case "$feedback_help" in
            *--feedback-stage*ingest*) ;;
            *) echo 'Missing feedback ingest command' >&2; exit 1 ;;
        esac
        docker run --rm --network none --entrypoint python3 -e SPARK_LOCAL_IP=127.0.0.1 \
            -e 'PYSPARK_SUBMIT_ARGS=--master local[2] --driver-memory 1g pyspark-shell' \
            "$id" -B /opt/data06/verify_image_runtime.py --spark-delta
        # Transfer tests only. Imports must resolve to the candidate's own data06 files.
        archive=$(mktemp)
        trap 'rm -f -- "$archive"' EXIT
        tar -cf "$archive" data-pipeline/tests infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py
        docker run --rm -i --pull never --network none --entrypoint sh -e SPARK_LOCAL_IP=127.0.0.1 \
            -e 'PYSPARK_SUBMIT_ARGS=--master local[2] --driver-memory 1g pyspark-shell' \
            "$id" -ec '
                dir=$(mktemp -d)
                cd "$dir"
                tar -xf -
                python3 -B infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py spark
            ' < "$archive"
        ;;
    day-close)
        run_python -c 'from pathlib import Path
if any((Path("/opt/data06") / f).exists() for f in ("live_decision.py", "live_recovery.py")):
    raise SystemExit("Unexpected live consumer modules in daily batch")'
        run_python -c 'import pyspark, delta, boto3; from soda_core.contracts import verify_contract_locally; from soda_sparkdf import SparkDataFrameDataSource; import sys; sys.path.insert(0, "/opt/data09"); import quality_summary, completion_guard, boundary_coverage, boundary_evidence, boundary_publish, online_commit, online_features.daily_interest'
        docker run --rm --network none --entrypoint sha256sum "$id" -c /opt/data09/day-close.sha256
        run_python /opt/data09/run.py --help
        ;;
    spark-decision)
        docker run --rm --network none --entrypoint sha256sum "$id" -c /opt/decision-fast/runtime.sha256
        run_python -c 'import refined, spark_decision'
        ;;
    airflow|airflow-task|ml)
        dags="$PWD/infra/srcs/kubernetes/airflow/dags"
        docker run --rm -i --network none --entrypoint python3 \
            --mount "type=bind,source=$dags,target=/opt/team-dags,readonly" \
            "$id" -B - "$target" < infra/srcs/kubernetes/ci-cd/dispatcher/check_dags.py
        ;;
    mlflow) run_python -c 'import mlflow, boto3, psycopg; print(mlflow.__version__)' ;;
    *) echo 'Unknown image test' >&2; exit 2 ;;
esac
printf 'Verified %s %s\n' "$target" "$id"
