#!/usr/bin/env bash
# Validate configuration before starting a single, fixed-speed replay process.
set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "Usage: bash start_replay.sh rehearsal|continuous" >&2
  exit 2
fi
case "$1" in
  rehearsal)
    replay_mode_arg=--remote-control
    export DATA06_REPLAY_NO_DAY_PAUSE=0
    ;;
  continuous)
    replay_mode_arg=--no-day-pause
    export DATA06_REPLAY_REMOTE_CONTROL=0
    ;;
  *) echo "Unknown replay mode: $1" >&2; exit 2 ;;
esac

: "${RUN_ID:?RUN_ID is required}"
: "${ACTION_TOPIC:?ACTION_TOPIC is required}"
: "${KAFKA_BOOTSTRAP_SERVERS:?KAFKA_BOOTSTRAP_SERVERS is required}"
replay_launch_speed="${DATA06_REPLAY_SPEED-10}"
replay_launch_retention="${DATA06_DECISION_ID_RETENTION_SECONDS-10800}"

# Same guard as the Spark/replayer contract. No source read or network request.
python3 -c '
import sys
from data06.replay_policy import validate_replay_speed
validate_replay_speed(float(sys.argv[1]), int(sys.argv[2]))
' "$replay_launch_speed" "$replay_launch_retention"

echo "replay_launch mode=$1 speed=$replay_launch_speed retention_seconds=$replay_launch_retention" >&2
extra_args=()
if [ "${DATA06_REPLAY_OPERATOR_CONTROL:-0}" = 1 ]; then extra_args+=(--operator-control); fi
if [ -n "${DATA06_REPLAY_START_UTC:-}" ]; then extra_args+=(--start "$DATA06_REPLAY_START_UTC"); fi
if [ -n "${DATA06_REPLAY_END_UTC:-}" ]; then extra_args+=(--end "$DATA06_REPLAY_END_UTC"); fi
if [ -n "${DATA06_REPLAY_PROGRESS_TOPIC:-}" ]; then extra_args+=(--kafka-progress-topic "$DATA06_REPLAY_PROGRESS_TOPIC"); fi
extra_args+=(--kafka-delivery-timeout-ms "${DATA06_REPLAY_DELIVERY_TIMEOUT_MS:-120000}")
exec python3 -u -m reco.replay_parquet "${REPLAY_PARQUET_PATH:-/input/events.parquet}" \
  --kafka-bootstrap "$KAFKA_BOOTSTRAP_SERVERS" --kafka-topic "$ACTION_TOPIC" \
  --kafka-user-key --kafka-in-flight 256 --speed "$replay_launch_speed" \
  --decision-id-retention-seconds "$replay_launch_retention" \
  --replay-run-id "$RUN_ID" "$replay_mode_arg" "${extra_args[@]}"
