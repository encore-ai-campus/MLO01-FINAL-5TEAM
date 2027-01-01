"""Reconcile the cloud topic allowlist with Kafka's packaged CLI. Never alter existing topics."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path


def desired(run_id, live_id=""):
    common = {"min.insync.replicas": "2", "message.timestamp.type": "LogAppendTime"}
    compressed = {**common, "compression.type": "zstd"}
    topics = {
        "rec_behavior": (6, compressed),
        "rec_behavior_clean": (6, {**compressed, "retention.ms": "2592000000"}),
        "rec_behavior_live": (6, common),
        "rec_behavior_live_clean": (6, common),
        "rec_feedback": (3, common),
        "rec_conversion_request": (6, {**common, "retention.ms": "604800000"}),
        "rec_conversion_request_failed": (6, common),
    }
    if run_id:
        if len(run_id) > 233 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", run_id):
            raise ValueError("Invalid replay run ID")
        topics[run_id + "-replay-progress"] = (1, {**common, "cleanup.policy": "compact", "retention.ms": "-1"})
    if live_id:
        if live_id.startswith("REPLACE_") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,232}", live_id):
            raise ValueError("Invalid live run ID")
        topics["live-judge-" + live_id] = (1, {"cleanup.policy": "compact", "min.insync.replicas": "2"})
    return topics


def live_counts(live_id):
    return {"rec_behavior_live": 6, "rec_behavior_live_clean": 6, "live-judge-" + live_id: 1}


def live_readiness(run, live_id):
    counts = live_counts(live_id)
    pattern = "^(" + "|".join(re.escape(name) for name in counts) + ")$"
    rows = run("get-offsets", "--topic", pattern, "--time", "-1").splitlines()
    expected = {(name, i) for name, count in counts.items() for i in range(count)}
    offsets = {}
    for row in rows:
        name, part, offset = row.split(":")
        offsets[name, int(part)] = int(offset)
    if set(offsets) != expected or len(rows) != len(expected):
        raise ValueError("Cannot verify all Live Decision partitions")
    # The judge writes its journal at startup, before the first user action.
    streams = [offset for (name, _), offset in offsets.items() if name != "live-judge-" + live_id]
    return {"live_empty": all(offset == 0 for offset in offsets.values()),
            "live_streams_empty": all(offset == 0 for offset in streams)}


def empty_live(run, live_id):
    return live_readiness(run, live_id)["live_empty"]


def kafka_cli(directory, brokers):
    seeds = ",".join(f"{ip}:9092" for ip in brokers.values())

    def run(tool, *args):
        cmd = [str(Path(directory) / f"kafka-{tool}.sh"), "--bootstrap-server", seeds, *args]
        return subprocess.run(cmd, check=True, text=True, capture_output=True, timeout=60).stdout

    return run


def check_cluster(run, cluster, brokers):
    status = run("metadata-quorum", "describe", "--status")
    if re.findall(r"(?m)^ClusterId:[ \t]+(\S+)", status) != [cluster]:
        raise ValueError("KRaft cluster ID differs from the cloud inventory")
    result = run("broker-api-versions")
    nodes = re.findall(r"(?m)^([0-9.]+):9092 \(id: (\d+) rack: [^)]*isFenced: false\) -> \(", result)
    if len(nodes) != 3 or {node: ip for ip, node in nodes} != brokers:
        raise ValueError("Expected all three unfenced cloud brokers and their advertised private addresses")


def partition_ok(line, ids):
    match = re.search(r"Leader:\s*(-?\d+)\s+Replicas:\s*([\d,]+)\s+Isr:\s*([\d,]+)", line)
    if not match:
        return False
    leader, replicas, synced = match.groups()
    return leader in ids and sorted(replicas.split(",")) == sorted(ids) == sorted(synced.split(","))


def check_topic(name, spec, lines, ids):
    count, options = spec
    headers = [row for row in lines if "PartitionCount:" in row]
    if len(headers) != 1 or not re.search(rf"PartitionCount:\s*{count}\s+ReplicationFactor:\s*3\s+", headers[0]):
        raise ValueError(f"{name}: unexpected partition count or replication factor")
    configs = headers[0].partition("Configs:")[2].strip()
    actual = dict(pair.split("=", 1) for pair in configs.split(",") if "=" in pair)
    if actual != options:
        raise ValueError(f"{name}: topic overrides differ from the reviewed settings")
    parts = [line for line in lines if "Partition:" in line]
    numbers = sorted(int(n) for row in parts for n in re.findall(r"Partition:\s*(\d+)", row))
    return numbers == list(range(count)) and all(partition_ok(row, ids) for row in parts)


def inspect(run, topics, ids):
    rows = {}
    for line in run("topics", "--describe", "--exclude-internal").splitlines():
        match = re.match(r"\s*Topic:\s+(\S+)", line)
        if match and match[1] in topics:
            rows.setdefault(match[1], []).append(line)
    unhealthy = [name for name, lines in rows.items() if not check_topic(name, topics[name], lines, ids)]
    return sorted(topics.keys() - rows.keys()), unhealthy


def create(run, name, spec):
    count, options = spec
    args = ["--create", "--if-not-exists", "--topic", name, "--partitions", str(count),
            "--replication-factor", "3"]
    for key, value in options.items():
        args.extend(["--config", f"{key}={value}"])
    return f"Created topic {name}." in run("topics", *args)


def reconcile(run, topics, ids, action):
    missing, unhealthy = inspect(run, topics, ids)
    if unhealthy:
        raise ValueError(f"Check leaders and ISR before provisioning: {unhealthy}")
    result = {"topics": sorted(topics), "missing": missing, "created": []}
    if action == "preflight" or not missing:
        return result
    if action != "apply":
        raise ValueError(f"Missing topics: {missing}")
    result["created"] = [name for name in missing if create(run, name, topics[name])]
    for attempt in range(10):
        if attempt:
            time.sleep(2)
        missing, unhealthy = inspect(run, topics, ids)
        if not missing and not unhealthy:
            result["missing"] = []
            return result
    raise ValueError(f"Topics not ready: {missing + unhealthy}")


def main(action, directory, cluster, mapping, runs):
    run_id, live_id = runs
    brokers = json.loads(mapping)
    run = kafka_cli(directory, brokers)
    check_cluster(run, cluster, brokers)
    result = reconcile(run, desired(run_id, live_id), brokers.keys(), action)
    if live_id and action != "preflight":
        result.update(live_readiness(run, live_id))
        result["live_id"] = live_id
    print(json.dumps(result))


if __name__ == "__main__":
    main(*sys.argv[1:5], sys.argv[5:])
