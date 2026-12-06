#!/bin/bash
# Run with the same identity as the broker. Lock the directory inode without
# creating a file inside the log directory before Kafka formats it.
set -eu
data_dir=$1
cluster_id=$2
node_id=$3
kafka_home=$4
config=$5
if [[ -f "$config" ]] && ! grep -Fxq "log.dirs=$data_dir" "$config"; then
    echo 'Existing Kafka configuration points to a different log directory.' >&2
    exit 1
fi
if [[ "${6:-}" == '--check' && ! -e "$data_dir" ]]; then
    exit 0
fi
exec 9<"$data_dir"
flock -x 9
if [[ -f "$data_dir/meta.properties" ]]; then
    grep -Fxq "cluster.id=$cluster_id" "$data_dir/meta.properties" &&
        grep -Fxq "node.id=$node_id" "$data_dir/meta.properties" || {
        echo 'Existing Kafka cluster ID or node ID differs from the inventory.' >&2
        exit 1
    }
    exit 0
fi
existing_entry=$(find "$data_dir" -mindepth 1 -maxdepth 1 -print -quit)
if [[ -n "$existing_entry" ]]; then
    echo 'Missing meta.properties in a nonempty Kafka log directory.' >&2
    exit 1
fi
if [[ "${6:-}" == '--check' ]]; then
    exit 0
fi
"$kafka_home/bin/kafka-storage.sh" format --cluster-id "$cluster_id" --config "$config"
echo KAFKA_STORAGE_FORMATTED
