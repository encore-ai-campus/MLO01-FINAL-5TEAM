"""Reconcile only the reviewed EBS driver objects on the native control plane."""

import json
import subprocess
import sys
import time

DRIVER = "ebs.csi.aws.com"
OWNER = "team5-cloud-ebs-csi"
MANAGEMENT = ["--server-side", "--field-manager=" + OWNER, "-f", "-"]


def kubectl(*args, body=None, diff=False):
    timeout = "320s" if args[0] == "rollout" else "45s"
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "--request-timeout=" + timeout, *args]
    data = json.dumps(body) if body is not None else None
    proc = subprocess.run(cmd, input=data, text=True, capture_output=True, timeout=360)
    if proc.returncode not in ((0, 1) if diff else (0,)):
        raise ValueError("EBS CSI kubectl " + args[0] + " failed. Check API access, ownership and events.")
    return proc.returncode if diff else proc.stdout


def get(*args):
    return json.loads(kubectl("get", *args, "-o", "json"))


def check_hosts(hosts):
    if (len(hosts) != 4 or len({w["instance"] for w in hosts}) != 4
            or len({w["name"] for w in hosts}) != 4 or len({w["vpc"] for w in hosts}) != 1):
        raise ValueError("Expected four distinct cloud workers in the same VPC")


def owned(objects):
    for obj in objects:
        meta = obj["metadata"]
        if (meta.get("labels", {}).get("app.kubernetes.io/managed-by") != OWNER
                or meta.get("ownerReferences") or meta.get("deletionTimestamp")
                or "meta.helm.sh/release-name" in meta.get("annotations", {})):
            raise ValueError("Refusing to take over " + obj["kind"] + " " + meta["name"])


def preflight(stack, hosts):
    check_hosts(hosts)
    for worker in hosts:
        node = get("node", worker["name"])
        labels = node["metadata"]["labels"]
        if (node["spec"].get("unschedulable") or labels.get("kubernetes.io/hostname") != worker["name"]
                or labels.get("kubernetes.io/os") != "linux" or "node-role.kubernetes.io/control-plane" in labels):
            raise ValueError("Check scheduling and hostname on " + worker["name"])
    raw = kubectl("get", "-f", "-", "--ignore-not-found", "-o", "json", body=stack)
    current = json.loads(raw) if raw.strip() else {"kind": "List", "items": []}
    owned(current["items"] if current["kind"] == "List" else [current])
    if kubectl("diff", *MANAGEMENT, body=stack, diff=True) == 0:
        return False
    # Validate the entire batch before persisting any of the controller's RBAC or workload objects.
    kubectl("apply", "--dry-run=server", *MANAGEMENT, body=stack)
    return True


def apply(stack):
    kubectl("apply", *MANAGEMENT, body=stack)


def reconcile(action, stack, different):
    if action not in ("apply", "verify", "preflight"):
        raise ValueError("Unsupported driver action")
    if action == "verify" and different:
        raise ValueError("EBS CSI installation missing or different from the approved release")
    if action != "apply" or not different:
        return False
    apply(stack)
    return True


def registered(worker, node, labels):
    drivers = [d for d in node.get("spec", {}).get("drivers", []) if d["name"] == DRIVER]
    if len(drivers) != 1 or drivers[0]["nodeID"] != worker["instance"]:
        return False
    zones = {"topology.ebs.csi.aws.com/zone", "topology.kubernetes.io/zone"}
    keys = zones.intersection(drivers[0].get("topologyKeys", []))
    return bool(keys) and all(labels.get(key) == worker["zone"] for key in keys)


def ready(hosts):
    registrations = get("csinodes")["items"]
    by_name = {obj["metadata"]["name"]: obj for obj in registrations}
    labels = {node["metadata"]["name"]: node["metadata"]["labels"] for node in get("nodes")["items"]}
    return all(registered(w, by_name.get(w["name"], {}), labels.get(w["name"], {})) for w in hosts)


def verify(hosts):
    for workload in ("deployment/ebs-csi-controller", "daemonset/ebs-csi-node"):
        kubectl("rollout", "status", "-n", "kube-system", workload, "--timeout=5m")
    daemon = get("-n", "kube-system", "daemonset", "ebs-csi-node")["status"]
    if daemon["desiredNumberScheduled"] != len(hosts) or daemon["numberReady"] != len(hosts):
        raise ValueError("EBS CSI node plugin is not ready on every worker")
    deadline = time.monotonic() + 120
    while not ready(hosts):
        if time.monotonic() >= deadline:
            raise ValueError("Verify the CSI instance ID and availability zone on every worker")
        time.sleep(5)


def run(action, stack, hosts):
    different = preflight(stack, hosts)
    changed = reconcile(action, stack, different)
    if action != "preflight":
        verify(hosts)
    return "changed" if changed else "pending" if different else "ok"


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin)
        print(run(sys.argv[1], data["stack"], data["hosts"]))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "EBS CSI verification failed: " + type(exc).__name__)
