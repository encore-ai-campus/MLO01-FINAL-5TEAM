"""Create a private, ignored JSON inventory from Terraform outputs."""

import argparse
import base64
import ipaddress
import json
import os
import re
import sys
import uuid
from pathlib import Path


def address(value):
    return str(ipaddress.IPv4Address(value))


def group(nodes, role):
    hosts = {}
    for name, node in sorted(nodes.items()):
        if node["role"] != role:
            continue
        host = {"ansible_host": address(node["private_ip"]), "expected_hostname": name}
        for field in ("expected_vcpus", "expected_memory_gib"):
            host[field] = node[field]
        if role == "kafka":
            host["kafka_node_id"] = int(name.split("-")[-1])
        if role in ("workers", "controlplane"):
            host["k8s_node_name"] = name
        hosts[name] = host
    return hosts


def backup_location(pgbackrest):
    if pgbackrest is None:
        return {}
    if not isinstance(pgbackrest, dict) or pgbackrest.get("region") != "ap-northeast-2":
        raise ValueError("Expected a Seoul pgBackRest repository")
    bucket = pgbackrest.get("bucket")
    if not isinstance(bucket, str) or not re.fullmatch(
        "[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket
    ):
        raise ValueError("Invalid pgBackRest bucket")
    # #432 reserves backup_s3_* for VM credentials and rejects them in Cloud.
    return {
        "cloud_pgbackrest_bucket": bucket,
        "cloud_pgbackrest_region": pgbackrest["region"],
    }


def cloud_groups(nodes, pgbackrest=None):
    pg = group(nodes, "primary") | group(nodes, "replicas")
    peers = [host["ansible_host"] + "/32" for host in pg.values()]
    children = {
        role: {"hosts": group(nodes, role)}
        for role in ("workers", "controlplane", "kafka")
    }
    # Stable during broker replacements. Reuse the original ID for restored storage.
    seed = uuid.uuid5(
        uuid.NAMESPACE_DNS, "mlo430.kafka." + nodes["kafka-01"]["subnet_id"]
    )
    cluster_id = base64.urlsafe_b64encode(seed.bytes).decode().rstrip("=")
    children["kafka"]["vars"] = {
        "kafka_cluster_id": os.getenv("CLOUD_KAFKA_CLUSTER_ID", cluster_id)
    }
    children["postgresql"] = {
        "hosts": pg,
        "vars": {
            **backup_location(pgbackrest),
            "postgresql_replication_cidrs": peers,
            "postgresql_client_cidrs": peers + ["127.0.0.1/32"],
        },
    }
    children["redis_servers"] = {"hosts": {"postgresql-01": {}}}
    etcd_cluster_name = "mlo430-cloud"
    children["etcd"] = {
        "children": {"postgresql": {}},
        "vars": {
            # etcd's initial-cluster-token identifies the cluster during bootstrap.
            "etcd_cluster_token": etcd_cluster_name,
        },
    }
    children["haproxy"] = {
        "children": {"postgresql": {}},
        "vars": {
            "haproxy_bind_host": "{{ ansible_host }}",
            "haproxy_advertised_rw_port": 5000,
            "haproxy_advertised_ro_port": 5001,
        },
    }
    return children


def inventory(mode, nodes, jump, pgbackrest=None):
    if mode == "cloud":
        groups = cloud_groups(nodes, pgbackrest)
    else:
        groups = {"training": {"hosts": group(nodes, "training")}}
    settings = {
        "ansible_user": "ubuntu",
        "ansible_ssh_common_args": f"-o ProxyJump=ubuntu@{address(jump)}",
    }
    return {"all": {"children": {mode: {"vars": settings, "children": groups}}}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cloud", "hybrid"))
    parser.add_argument("bastion")
    parser.add_argument(
        "--outputs",
        action="store_true",
        help="Read full terraform output -json from stdin instead of the instances output alone",
    )
    args = parser.parse_args()
    payload = json.load(sys.stdin)
    instances = payload["instances"]["value"] if args.outputs else payload
    backup = (
        payload.get("pgbackrest", {}).get("value")
        if args.outputs and args.mode == "cloud"
        else None
    )
    result = inventory(
        args.mode, instances, json.loads(args.bastion)["public_ip"], backup
    )
    target = (
        Path(__file__).resolve().parents[2]
        / "ansible/inventories"
        / args.mode
        / "hosts.generated.json"
    )
    pending = target.with_suffix(".tmp")
    with pending.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    os.replace(pending, target)
    print(target)
