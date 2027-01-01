"""Cloud live Redis sink. No VM offsets, secret contents or automatic ownership transfer."""
import json
import re
import subprocess
import sys
import time

NAME = "live-redis-consumer"
TOPIC = "rec_behavior_live_clean"
OWNER = "team5.cloud/managed-by"
IMAGE = ("seonghyeonjo2/final-project:data06-sha-5091f88@sha256:"
         "151058bd53dd41f568e4a30914cc7ea0317f4d61056f349e7c28aa2776a201e2")
INIT = ("seonghyeonjo2/final-project:api-sha-ab54bdf@sha256:"
        "5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2")
ARGS = """--stage redis --continuous --redis-direct --redis-direct-offsets kafka
--kafka $(KAFKA_BOOTSTRAP_SERVERS) --run-id $(RUN_ID) --topic $(ACTION_TOPIC)
--refined-topic $(REFINED_TOPIC) --prediction-topic rec_conversion_request
--prediction-input-calculator libs.features.redis_purchase_inputs:calculate
--prediction-input-version sequence-input-v1 --benchmark-progress --live-action-clock --batch-size 100""".split()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def environment(items, brokers, run):
    expected = dict(RUN_ID=run, KAFKA_BOOTSTRAP_SERVERS=brokers, ACTION_TOPIC="rec_behavior_live",
                    REFINED_TOPIC=TOPIC, DATA06_REPLAY_SPEED="1", DATA06_DECISION_ID_RETENTION_SECONDS="10800",
                    DATA06_INTEREST_STORAGE_FORMAT="compressed", DATA06_USER_STATE_STORAGE_FORMAT="compressed")
    expected["DATA06_REDIS_URL"] = {"secretKeyRef": {"name": "frontend-env", "key": "REDIS_URL"}}
    values = {e["name"]: e.get("valueFrom", e.get("value")) for e in items}
    require(len(items) == len(expected) and values == expected, "Wrong live settings, offsets or secret")


def pod(spec, brokers, run):
    worker, = spec["containers"]
    helper, = spec["initContainers"]
    require(spec.get("automountServiceAccountToken") is False and not spec.get("hostNetwork")
            and spec.get("serviceAccountName", "default") == "default", "Unexpected service identity")
    require(worker["name"] == "redis-consumer" and worker["image"] == IMAGE and helper["image"] == INIT,
            "Unreviewed consumer or metrics library")
    require(worker["command"] == ["python3", "-u", "/opt/data06/stream.py"] and worker["args"] == ARGS
            and not worker.get("envFrom"), "Wrong live consumer arguments")
    require(worker["readinessProbe"]["httpGet"]["port"] == 9110
            and worker["readinessProbe"]["httpGet"]["path"] == "/metrics", "Missing metrics probe")
    require({v["name"] for v in spec["volumes"] if "emptyDir" in v} == {"state", "metrics-library"}
            and len(spec["volumes"]) == 2, "Unexpected VM state or code override")
    require([m["mountPath"] for m in worker["volumeMounts"]] == ["/state", "/opt/data06/prometheus_client"],
            "Unexpected mount")
    environment(worker["env"], brokers, run)


def validate(doc, brokers, run):
    meta, spec = doc["metadata"], doc["spec"]
    require(doc["kind"] == "Deployment" and doc["apiVersion"] == "apps/v1"
            and meta["name"] == NAME and meta["namespace"] == "default", "Wrong cloud target")
    require(spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
            and spec["selector"] == {"matchLabels": {"app": NAME}}
            and spec["template"]["metadata"]["labels"]["app"] == NAME, "Require one Recreate consumer")
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,232}", run), "Invalid live ID")
    pod(spec["template"]["spec"], brokers, run)


def ready(log, group):
    lines = [line[19:] for line in log.splitlines() if line.startswith("DATA06_REDIS_READY ")]
    if not lines:
        return False
    info = json.loads(lines[-1])
    pos = info["positions"]
    return (info["group"] == group and set(pos) == set("012345")
            and all(type(n) is int and n >= 0 for n in pos.values()))


def applied(log):
    pairs = set()
    for line in log.splitlines():
        if line.startswith("DATA06_LATENCY "):
            start, decision, refined, end = json.loads(line.split(" ", 1)[1])
            if 0 < start <= decision <= refined <= end:
                pairs.add((start, end))
        if line.startswith("DATA06_REDIS_APPLIED "):
            rows = json.loads(line.split(" ", 1)[1])
            if any(0 <= part < 6 and offset >= 0 and (a, b) in pairs for part, offset, a, b in rows):
                return True
    return False


def offsets(text, group, ip):
    lag = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] != group:
            continue
        _, topic, part, current, end, delta, member, host, _ = fields
        require(topic == TOPIC and host.lstrip("/") in ip.split(",") and member != "-", "Wrong partition owner")
        if (current, end, delta) == ("-", "0", "-"):
            current = delta = "0"
        require(part not in lag and current.isdigit() and delta.isdigit()
                and int(end) - int(current) == int(delta), "Missing or inconsistent committed offset")
        lag[part] = int(delta)
    require(set(lag) == set("012345"), "Incomplete group offsets")
    return sum(lag.values())


def is_consumer(obj):
    meta = obj["metadata"]
    spec = obj["spec"]
    containers = spec.get("template", {}).get("spec", spec).get("containers", [])
    return (meta.get("name", "").startswith(NAME) or meta.get("labels", {}).get("app") == NAME
            or any("--live-action-clock" in w.get("args", []) and "redis" in w["args"] for w in containers))


def kube(*args, manifest=None):
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "-n", "default", *args]
    proc = subprocess.run(cmd, input=manifest, text=True, capture_output=True, timeout=150)
    require(proc.returncode == 0, "kubectl failed: " + args[0])
    return proc.stdout


def active():
    objects = json.loads(kube("get", "deployments,pods", "-o", "json"))["items"]
    return [o for o in objects if is_consumer(o) and o.get("status", {}).get("phase") not in ("Succeeded", "Failed")]


# Run inside the pinned data06 image. A normal recovery publication first
# deletes the old marker. First boot must never delete or replace any key.
DB1_SCRIPT = """
import sys
from datetime import datetime, timezone
import redis_recovery_ready as recovery

client = recovery.connect_redis(db=1)
if client.connection_pool.connection_kwargs.get("db") != 1:
    raise SystemExit("Expected live Redis DB 1")
if sys.argv[1] == "bootstrap":
    server = client.info("server")["run_id"]
    # Check emptiness and create the same three fields as data06 atomically.
    client.eval('''
        if redis.call("DBSIZE") ~= 0 then return 0 end
        if not string.find(redis.call("INFO", "server"), "run_id:" .. ARGV[1], 1, true) then
            return redis.error_reply("Redis server changed during first boot")
        end
        return redis.call("HSET", KEYS[1], "redis_run_id", ARGV[1],
            "checked_at", ARGV[2], "replay_run_id", "")
    ''', 1, recovery.READY_KEY, server, datetime.now(timezone.utc).isoformat())
    if client.dbsize() != 1:
        raise SystemExit("Nonempty DB 1 requires manual handoff")
if not recovery.is_ready(client, replay_run_id=None):
    raise SystemExit("DB 1 not ready. Verify the saved live snapshot before recovery")
"""


def bootstrap_db1():
    ref = dict(secretKeyRef=dict(name="frontend-env", key="REDIS_URL"))
    runner = dict(name="check", image=IMAGE, command=["python3", "-B", "-c", DB1_SCRIPT, "bootstrap"],
                  env=[dict(name="DATA06_REDIS_URL", valueFrom=ref)],
                  securityContext=dict(allowPrivilegeEscalation=False, capabilities=dict(drop=["ALL"])))
    spec = dict(automountServiceAccountToken=False, restartPolicy="Never", containers=[runner],
                imagePullSecrets=[dict(name="team5-dockerhub")])
    job = dict(apiVersion="batch/v1", kind="Job", metadata=dict(generateName="cloud-db1-ready-"),
               spec=dict(backoffLimit=0, activeDeadlineSeconds=100, ttlSecondsAfterFinished=300,
                         template=dict(spec=spec)))
    name = kube("create", "-f", "-", "-o", "name", manifest=json.dumps(job)).strip()
    require(name.startswith("job.batch/cloud-db1-ready-"), "Missing DB 1 readiness Job")
    kube("wait", "--for=condition=complete", name, "--timeout=120s")


def check_db1(name):
    kube("exec", name, "-c", "redis-consumer", "--", "python3", "-B", "-c", DB1_SCRIPT, "check")


def create(doc, mode, objects):
    require(mode == "empty" and not objects, "Existing data or owners require manual handoff")
    for secret in ("frontend-env", "team5-dockerhub"):
        kube("get", "secret", secret, "-o", "name")
    bootstrap_db1()
    doc["metadata"].setdefault("annotations", {})[OWNER] = "ansible-432"
    kube("create", "-f", "-", manifest=json.dumps(doc))


def existing(objects, brokers, run):
    deployments = [o for o in objects if o["kind"] == "Deployment"]
    if not deployments:
        return False
    doc, = deployments
    pods = [o for o in objects if o["kind"] == "Pod"]
    require(len(pods) <= 1 and all(o["metadata"]["name"].startswith(NAME + "-") for o in pods),
            "Unexpected second consumer")
    require(doc["metadata"].get("annotations", {}).get(OWNER) == "ansible-432", "Foreign owner")
    validate(doc, brokers, run)
    return True


def inspect_pod(brokers, run):
    objects = active()
    require(existing(objects, brokers, run), "Missing consumer")
    worker, = [o for o in objects if o["kind"] == "Pod"]
    pod(worker["spec"], brokers, run)
    status = worker["status"]
    require(status["phase"] == "Running" and status["containerStatuses"][0]["ready"]
            and not worker["metadata"].get("deletionTimestamp"), "Consumer not ready")
    # Calico SNAT presents this pod's worker address to brokers outside the pod network.
    return worker["metadata"]["name"], status["podIP"] + "," + status["hostIP"]


def check_judge(brokers, run):
    kube("rollout", "status", "deployment/live-decision", "--timeout=120s")
    judge = json.loads(kube("get", "deployment/live-decision", "-o", "json"))
    worker, = judge["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in worker["env"]}
    require(judge["metadata"].get("annotations", {}).get(OWNER) == "ansible-432"
            and judge["spec"]["replicas"] == 1 and env["RUN_ID"] == run and env["REFINED_TOPIC"] == TOPIC
            and env["KAFKA_BOOTSTRAP_SERVERS"] == brokers, "Live judge mismatch")


def deploy(doc, mode, brokers, run):
    check_judge(brokers, run)
    objects = active()
    new = not existing(objects, brokers, run)
    if new:
        create(doc, mode, objects)
    kube("rollout", "status", "deployment/" + NAME, "--timeout=120s")
    name, ip = inspect_pod(brokers, run)
    check_db1(name)
    group = run + "-redis-group"
    for _ in range(20):
        logs = kube("logs", name, "-c", "redis-consumer", "--tail=10000")
        started = ready(logs, group)
        if (started or not new) and (mode != "verify" or applied(logs)):
            return dict(created=new, group=group, ip=ip, ready_log=started, applied_checked=mode == "verify")
        time.sleep(3)
    raise ValueError("Missing initial Redis readiness or post-event application evidence")


def membership(text, group, ip):
    rows = [s.split() for s in text.splitlines() if s.split()[:1] == [group]]
    require(len(rows) == 1, "Expected one live group member")
    row, = rows
    # Kafka 4.4 also prints the current and target epochs for classic groups.
    classic = row[5:] == ["-", TOPIC + ":0,1,2,3,4,5", "-", "-"]
    legacy = "".join(row[5:]) == TOPIC + "(0,1,2,3,4,5)"
    require(row[2].lstrip("/") in ip.split(",") and row[4] == "6" and (classic or legacy),
            "Unexpected Kafka assignment")


def group_health(brokers, group, ip, cli, mode):
    def describe(*flags):
        args = [cli, "--bootstrap-server", brokers, "--describe", "--group", group, *flags]
        return subprocess.run(args, text=True, capture_output=True, check=True, timeout=45).stdout

    membership(describe("--members", "--verbose"), group, ip)
    lag = None
    if mode == "verify":
        lag = offsets(describe("--offsets"), group, ip)
        require(lag == 0, "Live consumer still has lag")
    print(json.dumps(dict(partitions=6, lag=lag)))


def main(mode, brokers, run):
    doc = json.load(sys.stdin)
    validate(doc, brokers, run)
    if mode == "contract":
        return
    require(mode in ("empty", "populated", "verify"), "Unknown operation")
    print(json.dumps(deploy(doc, mode, brokers, run)))


if __name__ == "__main__":
    if sys.argv[1] == "group":
        group_health(*sys.argv[2:])
    else:
        main(*sys.argv[1:])
