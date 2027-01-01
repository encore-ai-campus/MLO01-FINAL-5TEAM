"""Render two static cloud NFS volumes and only create missing objects."""

import ipaddress
import json
import subprocess
import sys

OWNER = "team5-cloud-storage"
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SHARES = (
    dict(name="airflow-shared", size="10Gi", uid=1000, gid=1000, mode="2775"),
    dict(name="delta-state", size="9Gi", uid=185, gid=0, mode="0755"),
)


def directories():
    yield dict(path="/srv/nfs", uid=0, gid=0, mode="0755")
    for share in SHARES:
        yield dict(path="/srv/nfs/" + share["name"], uid=share["uid"], gid=share["gid"], mode=share["mode"])
    for name in ("logs", "retraining"):
        yield dict(path="/srv/nfs/airflow-shared/" + name, uid=1000, gid=1000, mode="2775")
    # The live decision driver mounts this exact subPath. Root-squashed kubelet cannot create it.
    yield dict(path="/srv/nfs/delta-state/live-inline-v2-20261214", uid=185, gid=185, mode="0755")
    for name in ("day-close", "recovery", "recovery/active"):
        mode = "0700" if name == "recovery/active" else "0755"
        yield dict(path="/srv/nfs/delta-state/" + name, uid=185, gid=65534, mode=mode)


def volume_pair(server, share):
    name = share["name"]
    labels = {"app.kubernetes.io/managed-by": OWNER}
    volume = "cloud-" + name
    common = dict(accessModes=["ReadWriteMany"], volumeMode="Filesystem", storageClassName="")
    pv = dict(apiVersion="v1", kind="PersistentVolume", metadata=dict(name=volume, labels=labels),
              spec=dict(**common, capacity=dict(storage=share["size"]), persistentVolumeReclaimPolicy="Retain",
                        claimRef=dict(name=name, namespace="default"), mountOptions=["nfsvers=4.1", "hard"],
                        nfs=dict(server=server, path="/srv/nfs/" + name)))
    pvc = dict(apiVersion="v1", kind="PersistentVolumeClaim", metadata=dict(name=name, namespace="default", labels=labels),
               spec=dict(**common, volumeName=volume, resources=dict(requests=dict(storage=share["size"]))))
    return pv, pvc


def plan(nodes):
    if sorted(nodes) != [f"k8s-0{i}" for i in range(1, 5)] or len(set(nodes.values())) != 4:
        raise ValueError("Use four distinct cloud workers from #430")
    for address in nodes.values():
        ip = ipaddress.IPv4Address(address)
        if str(ip) != address or not any(ip in network for network in PRIVATE):
            raise ValueError("NFS requires private worker IPv4 addresses")
    # These shares are subdirectories of the OS disk, unlike the two dedicated VM filesystems.
    clients = " ".join(nodes[name] + "(rw,sync,subtree_check,root_squash)" for name in sorted(nodes))
    server = nodes["k8s-01"]
    volumes, claims = zip(*(volume_pair(server, share) for share in SHARES))
    exports = "".join("/srv/nfs/" + share["name"] + " " + clients + "\n" for share in SHARES)
    return dict(server=server, shares=SHARES, directories=list(directories()), exports=exports,
                objects=list(volumes + claims))


def kubectl(*args, objects=None):
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "--request-timeout=90s", *args]
    data = None
    if objects:
        cmd.extend(["-f", "-"])
        data = json.dumps(dict(apiVersion="v1", kind="List", items=objects))
    result = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=110)
    if result.returncode:
        raise ValueError("kubectl " + args[0] + " failed for cloud storage: " + result.stderr[:320])
    return result.stdout


def check_object(expected, current):
    meta = current["metadata"]
    name = meta["name"]
    if current["kind"] != expected["kind"] or meta.get("namespace") != expected["metadata"].get("namespace"):
        raise ValueError("Conflicting storage kind or namespace on " + name)
    if (meta.get("labels", {}).get("app.kubernetes.io/managed-by") != OWNER
            or meta.get("deletionTimestamp") or meta.get("ownerReferences")
            or current.get("status", {}).get("phase") in ("Released", "Failed", "Lost")):
        raise ValueError("Refusing to adopt or rebind " + name)
    spec = current["spec"]
    for key, value in expected["spec"].items():
        actual = spec.get(key, "" if key == "storageClassName" else None)
        if key == "claimRef" and actual:
            actual = {k: actual.get(k) for k in value}
        if key == "nfs" and actual and actual.get("readOnly") is False:
            actual = {k: actual[k] for k in actual if k != "readOnly"}
        if actual != value:
            raise ValueError("Conflicting " + key + " on " + name)


def missing(expected, items):
    by_name = {o["metadata"]["name"]: o for o in items}
    result = []
    for obj in expected:
        current = by_name.get(obj["metadata"]["name"])
        if not current:
            result.append(obj)
            continue
        check_object(obj, current)
        spec = current["spec"]
        if "claimRef" in spec:
            ref = spec["claimRef"]
            claim = by_name.get(ref["name"])
            if ref.get("uid") and (not claim or ref["uid"] != claim["metadata"].get("uid")):
                raise ValueError("Existing PV references a different claim")
        elif current.get("status", {}).get("phase") == "Bound" and spec["volumeName"] not in by_name:
            raise ValueError("Refusing to replace a missing bound PV")
    return result


def read(objects):
    raw = kubectl("get", "--ignore-not-found", "-o", "json", objects=objects)
    if not raw.strip():
        return []
    doc = json.loads(raw)
    return doc["items"] if doc["kind"] == "List" else [doc]


def reconcile(objects, action):
    if action not in ("apply", "preflight", "verify"):
        raise ValueError("Unsupported storage operation")
    pending = missing(objects, read(objects))
    if pending:
        if action == "verify":
            raise ValueError("Missing cloud NFS volumes or claims")
        kubectl("create", "--dry-run=server", objects=pending)
        if action == "apply":
            kubectl("create", objects=pending)
    if action == "preflight":
        return "pending" if pending else "ok"
    kubectl("wait", "--for=jsonpath={.status.phase}=Bound", "--timeout=75s", objects=objects)
    live = read(objects)
    if missing(objects, live) or any(o["status"]["phase"] != "Bound" for o in live):
        raise ValueError("Expected both static NFS volume pairs to be Bound")
    return "changed" if pending else "ok"


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        print(json.dumps(plan(payload)) if sys.argv[1] == "plan" else reconcile(payload, sys.argv[1]))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "Cloud storage check failed: " + type(exc).__name__)
