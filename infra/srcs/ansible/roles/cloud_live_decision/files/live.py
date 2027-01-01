"""Validate the #430 render and start only a fresh, single cloud Kafka judge."""

import json
import re
import subprocess
import sys
import time


NAME = "live-decision"
OLD = "live-spark-decision"
IMAGE = ("seonghyeonjo2/final-project:data06-sha-1ad9384@sha256:"
         "1b172cf8dd35bb0d504a78013bb29d1ac73e97c90f1275257f45f9ad654c2939")
OWNER = "team5.cloud/managed-by"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def environment(items, brokers):
    keys = [item["name"] for item in items]
    env = {item["name"]: item["value"] for item in items}
    run = env.get("RUN_ID", "")
    require(isinstance(run, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,232}", run)
            and not run.startswith("REPLACE_"), "Invalid live RUN_ID")
    expected = dict(RUN_ID=run, ACTION_TOPIC="rec_behavior_live", REFINED_TOPIC="rec_behavior_live_clean",
                    LIVE_STATE_TOPIC="live-judge-$(RUN_ID)", DATA06_DECISION_ID_RETENTION_SECONDS="10800",
                    KAFKA_BOOTSTRAP_SERVERS=brokers)
    require(env == expected and len(keys) == len(expected) and keys.index("RUN_ID") < keys.index("LIVE_STATE_TOPIC"),
            "Check live topics, RUN_ID order and cloud Kafka addresses")
    return run


def worker(spec, brokers):
    require(spec["automountServiceAccountToken"] is False and not spec.get("initContainers")
            and spec.get("serviceAccountName", "default") == "default", "Unexpected live credentials")
    container, = spec["containers"]
    require(container["name"] == NAME and container["image"] == IMAGE and
            container["command"] == ["python3", "-u", "/opt/data06/live_decision.py"]
            and not any(container.get(k) for k in ("args", "envFrom", "lifecycle")), "Wrong worker or handoff args")
    return environment(container["env"], brokers)


def validate(doc, brokers):
    meta, spec = doc["metadata"], doc["spec"]
    require(doc["apiVersion"] == "apps/v1" and doc["kind"] == "Deployment"
            and meta["name"] == NAME and meta["namespace"] == "default", "Unexpected live target")
    require(spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
            and spec["selector"] == {"matchLabels": {"app": NAME}}
            and spec["template"]["metadata"]["labels"]["app"] == NAME, "Require one Recreate worker")
    return worker(spec["template"]["spec"], brokers)


def check_legacy(objects):
    for obj in objects:
        meta = obj["metadata"]
        app = meta.get("labels", {}).get("app", "")
        if not (app.startswith(OLD) or meta.get("name", "").startswith(OLD)):
            continue
        if obj["kind"] == "Pod":
            require(obj.get("status", {}).get("phase") in ("Failed", "Succeeded"), "Live Spark pod still present")
        else:
            require(obj["spec"].get("replicas", 1) == 0 and not obj.get("status", {}).get("replicas"),
                    "Stop the existing Live Spark controller first")


def should_create(exists, empty, verify):
    if exists:
        return False
    require(empty is True, "Existing Kafka records require GitOps handoff")
    require(not verify, "Missing live-decision")
    return True


def evidence(logs, verify):
    ready = re.search(r"^LIVE_READY \d+ ", logs, re.M)
    return bool(ready and (not verify or re.search(r"^LIVE_COMMITTED \d+ \d+ \d+ ", logs[ready.end():], re.M)))


def kube(*args, manifest=None):
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "-n", "default", *args]
    return subprocess.run(cmd, input=manifest, text=True, check=True, stdout=subprocess.PIPE, timeout=150).stdout


def current(brokers, run):
    objects = json.loads(kube("get", "deployments,replicasets,pods", "-o", "json"))["items"]
    check_legacy(objects)
    existing = [o for o in objects if o["kind"] == "Deployment" and o["metadata"]["name"] == NAME]
    pods = [o for o in objects if o["kind"] == "Pod" and o["metadata"].get("labels", {}).get("app") == NAME]
    require(len(pods) <= 1 and (existing or not pods), "Conflicting live workers")
    if existing:
        doc, = existing
        require(doc["metadata"].get("annotations", {}).get(OWNER) == "ansible-432"
                and validate(doc, brokers) == run, "Unexpected live owner or release, review GitOps handoff")
    return bool(existing), pods


def check_logs(brokers, run, verify):
    kube("rollout", "status", "deployment/" + NAME, "--timeout=120s")
    exists, pods = current(brokers, run)
    require(exists and len(pods) == 1 and worker(pods[0]["spec"], brokers) == run, "Unexpected live Pod")
    name = pods[0]["metadata"]["name"]
    for _ in range(30):
        logs = kube("logs", name, "-c", NAME)
        if evidence(logs, verify):
            return
        time.sleep(3)
    raise ValueError("Missing LIVE_READY or requested LIVE_COMMITTED evidence")


def main(mode, brokers):
    doc = json.load(sys.stdin)
    run = validate(doc, brokers)
    if mode == "contract":
        print(run)
        return
    require(mode in ("empty", "populated", "verify"), "Invalid operation")
    exists, _ = current(brokers, run)
    create = should_create(exists, mode == "empty", mode == "verify")
    if create:
        doc["metadata"].setdefault("annotations", {})[OWNER] = "ansible-432"
        kube("get", "secret", "team5-dockerhub", "-o", "name")
        kube("create", "-f", "-", manifest=json.dumps(doc))
    check_logs(brokers, run, mode == "verify")
    print(json.dumps(dict(created=create, run=run, ready=True, committed_checked=mode == "verify")))


if __name__ == "__main__":
    main(*sys.argv[1:])
