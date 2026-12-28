"""Check GitOps pod references without copying Secret values to the agent."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
TEMPLATES = {"daily-task.yaml": "Pod", "pod_template_file.yaml": "Pod", "job.yaml": "Job"}
KEYS = 'go-template={{range $k, $v := .data}}{{printf "%s\\n" $k}}{{end}}'
BINARY = '{{range $k, $v := .binaryData}}{{printf "%s\\n" $k}}{{end}}'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pods(doc):
    kind = doc["kind"]
    require(doc["metadata"].get("namespace", "default") == "default", "wrong namespace")
    require(kind not in ("Secret", "SecretList", "List"), "unexpected object")
    if kind == "ConfigMap":
        for key, text in doc.get("data", {}).items():
            if key in TEMPLATES:
                inner = yaml.safe_load(text)
                require(inner["kind"] == TEMPLATES[key], "incorrect embedded template")
                yield from pods(inner)
    elif kind == "Pod":
        yield doc["spec"]
    elif kind in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
        yield doc["spec"]["template"]["spec"]
    elif kind == "CronJob":
        yield doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def references(pod):
    containers = pod["containers"] + pod.get("initContainers", [])
    for pull in pod.get("imagePullSecrets", []):
        yield "secret", pull["name"], {".dockerconfigjson"}, False
    for container in containers:
        for field, kind in (("configMap", "configmap"), ("secret", "secret")):
            for env in container.get("env", []):
                ref = env.get("valueFrom", {}).get(field + "KeyRef")
                if ref is not None:
                    yield kind, ref["name"], {ref["key"]}, ref.get("optional", False)
            for env in container.get("envFrom", []):
                ref = env.get(field + "Ref")
                if ref is not None:
                    yield kind, ref["name"], set(), ref.get("optional", False)
    for volume in pod.get("volumes", []):
        paths = {m["subPath"] for c in containers for m in c.get("volumeMounts", [])
                 if m["name"] == volume["name"] and m.get("subPath")}
        for source in [volume, *volume.get("projected", {}).get("sources", [])]:
            for field in ("configMap", "secret"):
                if field not in source:
                    continue
                ref = source[field]
                name = ref["secretName" if field == "secret" and source is volume else "name"]
                items = ref.get("items", [])
                keys = {item["key"] for item in items} if items else paths
                if not items and field == "configMap":
                    for container in containers:
                        command = " ".join(container.get("command", []) + container.get("args", []))
                        for mount in container.get("volumeMounts", []):
                            if mount["name"] == volume["name"] and "subPath" not in mount:
                                prefix = re.escape(mount["mountPath"].rstrip("/") + "/")
                                keys = keys | set(re.findall(prefix + r"([a-zA-Z0-9_.-]+)(?=\s|$)", command))
                yield field.lower(), name, keys, ref.get("optional", False)


def requirements(rendered, rules):
    secrets = yaml.safe_load((HERE.parent/"config/contracts.yaml").read_bytes())["secrets"]
    external = [n for group in rules["externalConfigMaps"].values() for n in group]
    owners = {n: app for app, group in rules["configMaps"].items() for n in group}
    require(len(set(external)) == len(external) and not set(external).intersection(owners)
            and len(owners) == sum(map(len, rules["configMaps"].values())), "ambiguous ConfigMap ownership")
    managed = {}
    for app, docs in rendered.items():
        require(docs and app in rules["applications"], "missing or unknown application")
        for doc in docs:
            if doc["kind"] == "ConfigMap":
                name = doc["metadata"]["name"]
                logical = name if name in owners else re.sub("-[a-z0-9]{10}$", "", name)
                require(owners.get(logical) == app and name not in managed, "invalid ConfigMap owner")
                managed[name] = set(doc.get("data", {})) | set(doc.get("binaryData", {}))
    needed = {}
    for app, docs in rendered.items():
        for doc in docs:
            for pod in pods(doc):
                for kind, name, keys, optional in references(pod):
                    require(type(optional) is bool and re.fullmatch("[a-z0-9][a-z0-9.-]*", name)
                            and all(re.fullmatch("[a-zA-Z0-9_.-]+", k) for k in keys), "invalid reference")
                    if kind == "secret":
                        require(name in secrets and keys <= set(secrets[name]), "unknown Secret or Secret key")
                        keys = keys or set(secrets[name])
                    elif name in managed:
                        require(keys <= managed[name], "missing managed ConfigMap key: " + name)
                        continue
                    elif name in owners:
                        require(owners[name] not in rendered, "missing managed ConfigMap: " + name)
                    else:
                        require(name in external, "unregistered ConfigMap: " + name)
                    needed.setdefault((kind, name, optional), set()).update(keys)
    return needed


def verify(needed, lookup):
    cache, warnings = {}, []
    for (kind, name, optional), keys in sorted(needed.items()):
        if (kind, name) not in cache:
            cache[kind, name] = lookup(kind, name)
        actual = cache[kind, name]
        if not actual or not keys <= actual:
            reason = f"{kind}/{name}: missing object or required keys"
            require(optional, reason)
            warnings.append(reason)
    return warnings


def job_inputs(cd, rendered, needed, day_image):
    """Validate next-run resources without executing anything from the GitOps checkout."""
    jobs = rendered.keys() & {"replay", "day-close"}
    if not jobs:
        return
    from policy_checks import runtime_fields
    from release import unique

    run_id = os.environ.get("CD_STREAM_RUN_ID", "")
    evidence = json.loads(os.environ.get("CD_JOB_EVIDENCE", "{}"), object_pairs_hook=unique)
    require(re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", run_id)
            and evidence.get("replay_run_id") == run_id, "missing or stale Job evidence")
    keys = ("RUN_ID", "ACTION_TOPIC", "REFINED_TOPIC", "DATA06_REPLAY_SPEED")
    run = runtime_fields(cd, "redis-consumer-run", keys)
    require(run == runtime_fields(cd, "nov-full-20261212-run", keys)
            and run.get("RUN_ID") == run_id
            and runtime_fields(cd, "airflow-training", ("REPLAY_RUN_ID",)).get("REPLAY_RUN_ID") == run_id,
            "replay settings differ")
    topics = {run.get(k, "") for k in ("ACTION_TOPIC", "REFINED_TOPIC")}
    require(len(topics) == 2 and all(t not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.-]{1,249}", t)
                                     for t in topics), "invalid replay topics")
    try:
        speed = float(run["DATA06_REPLAY_SPEED"])
    except (TypeError, ValueError):
        raise ValueError("invalid replay speed") from None
    require(math.isfinite(speed) and 0 < speed < 18, "unsafe replay speed")
    require(cd.kube("get", "pvc", "delta-state", "-o", "jsonpath={.status.phase}").strip() == "Bound",
            "delta-state not bound")
    for app in jobs:
        doc, = rendered[app]
        require(doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == app + "-template",
                "unexpected Job template")
        job = yaml.safe_load(doc["data"]["job.yaml"])
        pod, = pods(doc)
        init, final = ([], "producer") if app == "replay" else (["quality", "rank"], "publish")
        require(job["apiVersion"] == "batch/v1" and job["spec"]["backoffLimit"] == 0
                and pod["restartPolicy"] == "Never"
                and [c["name"] for c in pod.get("initContainers", [])] == init
                and [c["name"] for c in pod["containers"]] == [final], "unexpected Job stages")
        volumes = {v["name"]: v for v in pod["volumes"]}
        name = "source" if app == "replay" else "state"
        claim = volumes[name]["persistentVolumeClaim"]
        require(claim["claimName"] == "delta-state", "wrong Job claim")
        stages = pod.get("initContainers", []) + pod["containers"]
        require(all(c["image"] == doc["data"]["image"] for c in stages), "inconsistent Job images")
        needed["secret", "team5-dockerhub", False] = {".dockerconfigjson"}
        if app == "replay":
            producer, = stages
            for key in ("RUN_ID", "ACTION_TOPIC", "DATA06_REPLAY_SPEED", "KAFKA_BOOTSTRAP_SERVERS"):
                source = "pipeline-config" if key == "KAFKA_BOOTSTRAP_SERVERS" else "redis-consumer-run"
                field, = [v for v in producer["env"] if v["name"] == key]
                ref = field["valueFrom"]["configMapKeyRef"]
                require(ref["name"] == source and ref["key"] == key and not ref.get("optional"),
                        "unexpected replay input source")
            mount, = [m for m in producer["volumeMounts"] if m["name"] == name]
            require(mount["mountPath"] == "/input/events.parquet" and claim.get("readOnly") is True and mount.get("readOnly") is True
                    and mount.get("subPathExpr") == "releases/$(RUN_ID)/workload.parquet"
                    and evidence.get("workload_path") == f"releases/{run_id}/workload.parquet",
                    "unconfirmed replay input")
            require(runtime_fields(cd, "pipeline-config", ("KAFKA_BOOTSTRAP_SERVERS",))
                    .get("KAFKA_BOOTSTRAP_SERVERS", "").strip(), "missing replay brokers")
            continue

        require(evidence.get("release_template") is True, "unconfirmed day-close launcher")
        redis = evidence.get("online_redis_secret", "")
        require(re.fullmatch("[a-z0-9][a-z0-9.-]*", redis), "invalid online Redis reference")
        needed.setdefault(("secret", redis, False), set()).add("REDIS_URL")
        needed.setdefault(("configmap", "delta-storage", False), set()).update(
            {"DATA06_SILVER_DELTA_URI", "core-site.xml"})
        needed["secret", "delta-rustfs-credentials", False] = {"rustfs-spark.jceks"}
        needed["secret", "fallback-publisher", False] = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
        # Promotion renders the previous main. Recovery renders the actual restoration target.
        image = doc["data"]["image"] if day_image is None else day_image
        require(re.fullmatch(r"seonghyeonjo2/final-project:daily-batch-(sha-[0-9a-f]{7}|v[0-9]+)@sha256:[0-9a-f]{64}",
                             image), "invalid day-close image")
        if ":daily-batch-v" in image:
            needed["configmap", "day-batch-redis-14e677942425", False] = {
                "run.py", "boundary_coverage.py", "boundary_evidence.py",
                "boundary_publish.py", "online_commit.py", "daily_interest.py"}


def guard(cd, repo, apps, base, revision, *, day_image=None):
    if not apps:
        return
    try:
        rules = yaml.safe_load(subprocess.check_output(
            ["git", "show", base + ":migration/ownership/sources.yaml"], cwd=repo,
            stderr=subprocess.PIPE, timeout=30))
        rendered = {app: [doc for doc in yaml.safe_load_all(cd.remote(
            "argocd", "app", "manifests", app, "--revision", revision)) if doc is not None] for app in apps}
        require(all(any(True for doc in docs for _ in pods(doc)) for docs in rendered.values()),
                "no workload template found")
        needed = requirements(rendered, rules)
        job_inputs(cd, rendered, needed, day_image)

        def lookup(kind, name):
            template = KEYS + (BINARY if kind == "configmap" else "")
            raw = cd.kube("get", kind, name, "--ignore-not-found", "-o", template)
            return set(raw.splitlines())

        warnings = verify(needed, lookup)
    except Exception as exc:
        cd.audit("batch", "reference-blocked", reason=str(exc) if type(exc) is ValueError else type(exc).__name__)
        raise RuntimeError("external reference check failed") from None
    cd.audit("batch", "references-checked", revision=revision, count=len(needed), optional=warnings)


def inventory(root):
    rules = yaml.safe_load((root/"migration/ownership/sources.yaml").read_bytes())
    apps = {doc["metadata"]["name"]: doc["spec"]["source"]["path"]
            for doc in yaml.safe_load_all((HERE/"gitops-main.yaml").read_bytes())}
    require(apps == rules["applications"], "GitOps app paths differ")
    rendered = {}
    for app, directory in apps.items():
        require((root/directory/"kustomization.yaml").is_file(), "missing kustomization: " + app)
        raw = subprocess.check_output(["kubectl", "kustomize", str(root/directory)],
                                      stderr=subprocess.PIPE, timeout=45)
        rendered[app] = list(yaml.safe_load_all(raw))
    return requirements(rendered, rules)


if __name__ == "__main__":
    try:
        refs = inventory(Path(sys.argv[1]))
        for (kind, name, optional), keys in sorted(refs.items()):
            print(kind, name, "optional" if optional else "required", len(keys))
        print("Static references only. Live objects not checked.")
    except Exception as exc:
        sys.exit("Incomplete GitOps inventory: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
