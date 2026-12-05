#!/bin/bash
set -euo pipefail
bin="$1/bin"
bootstrap=$2
token=$(cat /proc/sys/kernel/random/uuid)
topic="infra-kafka-check-$token"

topic_command() {
    timeout 30s "$bin/kafka-topics.sh" --bootstrap-server "$bootstrap" --topic "$topic" "$@"
}
topic_command --create --partitions 3 --replication-factor 3
# Only delete the topic whose creation succeeded in this run.
trap 'status=$?; topic_command --delete || status=1; exit "$status"' EXIT

ready=false
for attempt in {1..10}; do
    if topic_command --describe | awk '/Partition: [0-9]+/ && /Isr: [0-9]+,[0-9]+,[0-9]+/ {n++} END {exit n != 3}'; then
        ready=true
        break
    fi
    sleep 2
done
if [[ "$ready" != true ]]; then
    echo 'Expected three in-sync replicas for all three partitions.' >&2
    exit 1
fi

printf '%s\n' "$token" | timeout 40s "$bin/kafka-console-producer.sh" \
    --bootstrap-server "$bootstrap" --topic "$topic" --sync --request-required-acks all
reply=$(timeout 40s "$bin/kafka-console-consumer.sh" --bootstrap-server "$bootstrap" \
    --topic "$topic" --from-beginning --max-messages 1 --timeout-ms 30000)
if [[ "$reply" != "$token" ]]; then
    echo 'Consumed Kafka record did not match the published record.' >&2
    exit 1
fi
