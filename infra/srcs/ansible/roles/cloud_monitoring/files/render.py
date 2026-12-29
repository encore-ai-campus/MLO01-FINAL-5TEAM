"""Assemble the cloud stack locally without deploying on-premises scrape jobs."""

import hashlib
import ipaddress
import json
import sys
from copy import deepcopy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
KUBE = ROOT / "kubernetes"
PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def components(name):
    source = KUBE / name / "components.yaml"
    return {item["kind"]: item for item in yaml.safe_load_all(source.read_text("utf-8"))
            if item["metadata"]["name"] in (name, name + "-data", name + "-datasources")}


def check_storage(storage, claim):
    storage_class, supplied = storage
    expected = {
        "apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "cloud-gp3"},
        "provisioner": "ebs.csi.aws.com", "parameters": {"type": "gp3", "encrypted": "true"},
        "volumeBindingMode": "WaitForFirstConsumer", "reclaimPolicy": "Delete", "allowVolumeExpansion": True,
    }
    claim["spec"]["storageClassName"] = "cloud-gp3"
    if storage_class != expected or supplied != claim:
        raise ValueError("Expected the reviewed #430 cloud-gp3 and prometheus-data storage output")


def check_targets(jobs):
    job, = jobs
    if job["job_name"] != "aws-vm" or "http_sd_configs" in job:
        raise ValueError("Only the static AWS job is supported")
    hosts, addresses = set(), set()
    for target in job["static_configs"]:
        endpoint, = target["targets"]
        address, port = endpoint.split(":")
        ip = ipaddress.IPv4Address(address)
        if port != "9100" or not any(ip in network for network in PRIVATE):
            raise ValueError("Expected a private IPv4 node exporter endpoint")
        if target["labels"]["environment"] != "cloud":
            raise ValueError("Non-cloud labels are not allowed")
        addresses.add(ip)
        hosts.add(target["labels"]["host"])
    if len(job["static_configs"]) != 11 or len(hosts) != 11 or len(addresses) != 11:
        raise ValueError("Expected 11 unique cloud hosts and private addresses")


def config_map(name, data):
    return {"apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": "kube-system"}, "data": data}


def dashboards():
    path = KUBE / "grafana/dashboards"
    home = json.loads((path / "aws.json").read_text("utf-8"))
    home["links"] = []
    detail = json.loads((path / "vm-detail.json").read_text("utf-8"))
    detail["links"] = [link for link in detail["links"] if link["url"] == "/d/" + home["uid"]]
    job = next(var for var in detail["templating"]["list"] if var["name"] == "job")
    job.update(query="AWS : aws-vm", current={"text": "AWS", "value": "aws-vm"}, hide=2)
    # The shared detail page also has pod panels requiring a separate workload stack.
    summary, = [p for p in detail["panels"] if p["type"] == "stat" and p["title"] == "${host}"]
    cpu, memory = [p for p in detail["panels"] if p["type"] == "timeseries"]
    cpu["gridPos"]["y"] = memory["gridPos"]["y"] = 4
    disk = deepcopy(memory)
    disk.update(id=max(panel["id"] for panel in detail["panels"]) + 1,
                title="루트 디스크 사용률", gridPos={"x": 0, "y": 10, "w": 24, "h": 6})
    selector = '{job="aws-vm",environment="cloud",host="${host}",mountpoint="/"}'
    disk["targets"][0]["expr"] = (
        f"100 * (1 - node_filesystem_avail_bytes{selector} / node_filesystem_size_bytes{selector})"
    )
    detail["panels"] = [summary, cpu, memory, disk]
    return config_map("grafana-dashboards", {"aws.json": json.dumps(home, ensure_ascii=False),
                                            "vm-detail.json": json.dumps(detail, ensure_ascii=False)})


def deployment(base, configs):
    resource = base["Deployment"]
    template = resource["spec"]["template"]
    digest = hashlib.sha256(json.dumps(configs, sort_keys=True).encode()).hexdigest()
    template["metadata"].setdefault("annotations", {})["team5.io/monitoring-config"] = digest
    spec = template["spec"]
    spec["affinity"] = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
        "nodeSelectorTerms": [{"matchExpressions": [
            {"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}
        ]}]
    }}}
    if resource["metadata"]["name"] == "grafana":
        env = spec["containers"][0]["env"]
        home, = [item for item in env if item["name"] == "GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"]
        home["value"] = "/etc/grafana/dashboards/aws.json"
    else:
        # Static targets do not require a Kubernetes API token or cluster-wide discovery.
        spec["automountServiceAccountToken"] = False
    return resource


def stack(storage, jobs):
    check_targets(jobs)
    prom, grafana = components("prometheus"), components("grafana")
    check_storage(storage, prom["PersistentVolumeClaim"])
    grafana["PersistentVolumeClaim"]["spec"]["storageClassName"] = "cloud-gp3"
    config = {"global": {"scrape_interval": "15s"}, "scrape_configs": jobs}
    scrape = config_map("prometheus-config", {"prometheus.yml": yaml.safe_dump(config, sort_keys=False)})
    panels = dashboards()
    items = [
        *deepcopy(storage), grafana["PersistentVolumeClaim"], prom["ServiceAccount"],
        scrape, grafana["ConfigMap"], panels, prom["Service"], grafana["Service"],
        deployment(prom, [scrape]), deployment(grafana, [grafana["ConfigMap"], panels]),
    ]
    for item in items:
        item["metadata"].setdefault("labels", {})["app.kubernetes.io/managed-by"] = "team5-cloud-monitoring"
    return {"apiVersion": "v1", "kind": "List", "items": items}


if __name__ == "__main__":
    with Path(sys.argv[1]).open(encoding="utf-8") as stream:
        manifest = stack(list(yaml.safe_load_all(stream)), yaml.safe_load(sys.stdin))
    print(json.dumps(manifest, ensure_ascii=False))
