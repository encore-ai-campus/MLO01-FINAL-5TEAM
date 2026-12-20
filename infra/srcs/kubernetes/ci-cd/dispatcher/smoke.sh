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
# Verify the exact files that the legacy stream ConfigMaps can shadow.
case "$target" in
    redis-consumer) files=redis_kafka.py ;;
    spark) files='refined.py delta_memory.py feature_history.py' ;;
    *) files='' ;;
esac
for file in $files; do
    # Compare LF-normalized bytes using the same interpreter as the candidate.
    docker run --rm -i --network none --entrypoint python3 "$id" -B -c '
import pathlib, sys
source = sys.stdin.buffer.read().replace(b"\r\n", b"\n")
image = pathlib.Path("/opt/data06", sys.argv[1]).read_bytes().replace(b"\r\n", b"\n")
if not source or source != image:
    sys.exit("Unexpected stream code: " + sys.argv[1])
' "$file" < "data-pipeline/data06/$file"
done
case "$target" in
    frontend) run_python -c 'import django; import store' ;;
    backend) run_python -c 'import fastapi, uvicorn' ;;
    conversion-worker)
        run_python -c 'import conversion_request_worker as w; assert w.DRAIN_DIR and callable(w.ConversionRequestWorker.control_fetch)'
        run_python /app/conversion_request_worker.py --help >/dev/null
        ;;
    redis-consumer) run_python /opt/data06/verify_image_runtime.py ;;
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
        ;;
    day-close)
        run_python -c 'import pyspark, delta, boto3; from soda_core.contracts import verify_contract_locally; from soda_sparkdf import SparkDataFrameDataSource; import sys; sys.path.insert(0, "/opt/data09"); import quality_summary, completion_guard'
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
