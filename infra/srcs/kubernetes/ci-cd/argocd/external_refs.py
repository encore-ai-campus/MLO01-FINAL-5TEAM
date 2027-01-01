"""Check GitOps pod references without copying Secret values to the agent."""
from functools import partial
from typing import NamedTuple
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

from airflow_policy import MATERIAL_KEYS
import runtime_code
import stream_guard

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


def env_references(container, field, kind):
    for env in container.get("env", []):
        ref = env.get("valueFrom", {}).get(field + "KeyRef")
        if ref is not None:
            if kind == "secret" and ref["name"] == TOSS_SECRET_RESOURCE_NAME:
                require(container.get("name") == "django" and env["name"] in TOSS_KEYS
                        and env["name"] == ref["key"], "unexpected payment key binding")
            yield kind, ref["name"], {ref["key"]}, ref.get("optional", False)
    for env in container.get("envFrom", []):
        ref = env.get(field + "Ref")
        if ref is not None:
            yield kind, ref["name"], set(), ref.get("optional", False)


def references(pod):
    containers = pod["containers"] + pod.get("initContainers", [])
    for pull in pod.get("imagePullSecrets", []):
        yield "secret", pull["name"], {".dockerconfigjson"}, False
    for container in containers:
        for field, kind in (("configMap", "configmap"), ("secret", "secret")):
            yield from env_references(container, field, kind)
    for volume in pod.get("volumes", []):
        paths = {m["subPath"] for c in containers for m in c.get("volumeMounts", [])
                 if m["name"] == volume["name"] and m.get("subPath")}
        for source in [volume, *volume.get("projected", {}).get("sources", [])]:
            for field in ("configMap", "secret"):
                if field not in source:
                    continue
                ref = source[field]
                name = ref["secretName" if field == "secret" and source is volume else "name"]
                require(field != "secret" or name != TOSS_SECRET_RESOURCE_NAME, "unexpected payment volume")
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


def check_templates(rendered):
    for app in rendered.keys() & {"airflow", "airflow-task-release"}:
        check_material_sources(app, rendered[app])
    for app in rendered.keys() & JOBS:
        doc, = rendered[app]
        require(doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == app + "-template",
                "unexpected Job template")
        job_template(app, doc["data"])


def check_material_sources(app, docs):
    """Both CI and CD render these resources. The per-run inputs must remain external."""
    for doc in docs:
        fields = set(doc.get("data", {})) | set(doc.get("binaryData", {}))
        require(fields.isdisjoint(MATERIAL_KEYS), "Materials belong to external airflow-training")
        for pod in pods(doc):
            for container in pod.get("initContainers", []) + pod["containers"]:
                check_material_container(container, app == "airflow")


def check_material_container(container, training):
    direct = {item["name"] for item in container.get("env", [])}
    require(direct.isdisjoint(MATERIAL_KEYS), "Direct environment overrides airflow-training")
    sources = [entry for entry in container.get("envFrom", [])
               if entry.get("configMapRef", {}).get("name") == "airflow-training"]
    expected = [{"configMapRef": {"name": "airflow-training"}}] if training else []
    require(sources == expected, "Unexpected airflow-training binding")


def effective_pods(doc, defer_publisher):
    for pod in pods(doc):
        if defer_publisher:
            # check_templates verified this embedded Job. batch_dependencies
            # resolves just the publish envFrom against the effective launcher.
            publisher, = pod["containers"]
            publisher.pop("envFrom")
        yield pod


TOSS_SECRET_RESOURCE_NAME = "frontend-toss-test"
TOSS_KEYS = {"TOSS_CLIENT_KEY", "TOSS_SECRET_KEY"}


def payment_mode(rendered):
    """Resolve the exact rendered ConfigMap and reject misdirected payment keys."""
    docs = rendered.get("frontend", [])
    maps = {d["metadata"]["name"]: d.get("data", {}) for d in docs if d["kind"] == "ConfigMap"}
    for doc in docs:
        if doc["kind"] != "Deployment" or doc["metadata"]["name"] != "frontend":
            continue
        pod = doc["spec"]["template"]["spec"]
        django, = [c for c in pod["containers"] if c["name"] == "django"]
        entries = django.get("env", [])
        env = {v["name"]: v for v in entries}
        if not (TOSS_KEYS | {"TOSS_ENABLED"}).intersection(env):
            return None  # Older rollback revision.
        require(len(entries) == len(env), "duplicate payment environment")
        ref = env.get("TOSS_ENABLED", {}).get("valueFrom", {}).get("configMapKeyRef", {})
        name = ref.get("name")
        require(name in maps and ref == {"name": name, "key": "TOSS_ENABLED"}, "wrong payment switch")
        flag = maps[name].get("TOSS_ENABLED")
        require(flag in ("0", "1"), "invalid payment switch")
        for key in TOSS_KEYS:
            expected = dict(name=key, valueFrom=dict(secretKeyRef=dict(name=TOSS_SECRET_RESOURCE_NAME, key=key, optional=True)))
            require(env.get(key) == expected, "invalid payment Secret reference")
        if flag == "1":
            origin = env.get("DJANGO_PUBLIC_ORIGIN", {}).get("valueFrom", {}).get("configMapKeyRef", {})
            require(origin == {"name": name, "key": "DJANGO_PUBLIC_ORIGIN"}
                    and re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?", maps[name].get("DJANGO_PUBLIC_ORIGIN", ""))
                    and django.get("startupProbe", {}).get("exec", {}).get("command"), "missing payment safeguards")
        return flag
    return None


def app_references(rendered, effective_jobs):
    for app, docs in rendered.items():
        for doc in docs:
            for pod in effective_pods(doc, effective_jobs and app == "day-close"):
                yield from ((app, ref) for ref in references(pod))


def requirements(rendered, rules, *, effective_jobs=False, scoped=False):
    check_templates(rendered)
    payment = payment_mode(rendered)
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
    needed = runtime_code.bindings(rendered, rules, scoped=scoped or effective_jobs)
    for app, ref in app_references(rendered, effective_jobs):
        kind, name, keys, optional = ref
        require(type(optional) is bool and re.fullmatch("[a-z0-9][a-z0-9.-]*", name)
                and all(re.fullmatch("[a-zA-Z0-9_.-]+", k) for k in keys), "invalid reference")
        if kind == "secret" and name == TOSS_SECRET_RESOURCE_NAME:
            require(app == "frontend" and payment is not None and keys and optional,
                    "unexpected payment Secret consumer")
            if payment == "0":
                continue
            optional = False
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
        if kind == "secret" and name == "frontend-env":
            require(TOSS_KEYS.isdisjoint(actual or ()), "payment keys in shared frontend Secret")
        if kind == "secret" and name in ("airflow-metadata", "airflow-model-access"):
            require(not set(MATERIAL_KEYS).intersection(actual or ()), "Secret shadows airflow-training")
        if not actual or not keys <= actual:
            reason = f"{kind}/{name}: missing object or required keys"
            require(optional, reason)
            warnings.append(reason)
    return warnings


JOBS = {"replay", "day-close"}
RUN_MAPS = ("redis-consumer-run", "nov-full-20261212-run")
RUN_FIELDS = ("RUN_ID", "ACTION_TOPIC", "REFINED_TOPIC", "DATA06_REPLAY_SPEED")
BROKERS = "KAFKA_BOOTSTRAP_SERVERS"
BATCH_FIELDS = ("RUN_ID", "UTC_DAY", "COMPLETION_FILE", "OCTOBER_PARQUET", "ATTEMPT", "REVISION")
BATCH_CODE = {"run.py", "boundary_coverage.py", "boundary_evidence.py",
              "boundary_publish.py", "online_commit.py", "daily_interest.py"}


def replay_bindings(producer):
    refs = {k: "redis-consumer-run" for k in ("RUN_ID", "ACTION_TOPIC", "DATA06_REPLAY_SPEED")}
    refs[BROKERS] = "pipeline-config"
    expected = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name=v, key=k))) for k, v in refs.items()]
    env = producer.get("env", [])
    require(not producer.get("envFrom") and len(env) == len(expected) and all(e in env for e in expected),
            "unexpected replay input source")
    mount, = [m for m in producer["volumeMounts"] if m["name"] == "source"]
    require(mount == dict(name="source", mountPath="/input/events.parquet", readOnly=True,
                          subPathExpr="releases/$(RUN_ID)/workload.parquet"), "wrong replay workload mount")
    args = producer["args"]
    for flag, value in (("--kafka-bootstrap", "$(KAFKA_BOOTSTRAP_SERVERS)"), ("--kafka-topic", "$(ACTION_TOPIC)")):
        require(args.count(flag) == 1 and args[args.index(flag)+1:args.index(flag)+2] == [value]
                and not any(arg.startswith(flag + "=") for arg in args), "unexpected Kafka argument")


def batch_bindings(template, stages):
    annotations = template["metadata"]["annotations"]
    fields = {"DATA06_SILVER_DELTA_URI": dict(configMapKeyRef=dict(name="delta-storage", key="DATA06_SILVER_DELTA_URI"))}
    for key in BATCH_FIELDS:
        name = "day-close.team5.io/" + key.lower().replace("_", "-")
        require(annotations.get(name) == ("1" if key in ("ATTEMPT", "REVISION") else ""),
                "day-close inputs must be assigned by the launcher")
        fields[key] = dict(fieldRef=dict(fieldPath=f"metadata.annotations['{name}']"))
    for stage in stages:
        env = [item for item in stage["env"] if item["name"] in fields]
        require(len(env) == len(fields) and all(dict(name=k, valueFrom=v) in env for k, v in fields.items()),
                "unexpected day-close input source")
        publisher = stage["name"] == "publish"
        sources = [dict(secretRef=dict(name="fallback-publisher"))] if publisher else []
        require(stage.get("envFrom", []) == sources, "unexpected day-close publisher reference")
    volumes = {v["name"]: v for v in template["spec"]["volumes"]}
    require(volumes["hadoop"].get("configMap") == dict(name="delta-storage", items=[
        dict(key="core-site.xml", path="core-site.xml")]), "unexpected day-close storage")
    require(volumes["spark-credentials"].get("secret") == dict(secretName="delta-rustfs-credentials", items=[
        dict(key="rustfs-spark.jceks", path="rustfs-spark.jceks")]), "unexpected day-close credential reference")


def job_template(app, data):
    """Check the references actually used by the Job, independently of resource availability."""
    require(set(data) == {"image", "job.yaml"}, "unexpected Job template data")
    job = yaml.safe_load(data["job.yaml"])
    template = job["spec"]["template"]
    pod = template["spec"]
    replay = app == "replay"
    init, final = ([], "producer") if replay else (["quality", "rank"], "publish")
    require(job["kind"] == "Job" and job["apiVersion"] == "batch/v1" and job["spec"]["backoffLimit"] == 0
            and pod["restartPolicy"] == "Never"
            and [c["name"] for c in pod.get("initContainers", [])] == init
            and [c["name"] for c in pod["containers"]] == [final], "unexpected Job stages")
    stages = pod.get("initContainers", []) + pod["containers"]
    role = "data06-sha-[a-f0-9]{7}" if replay else "daily-batch-(?:sha-[0-9a-f]{7}|v[0-9]+)"
    require(re.fullmatch("seonghyeonjo2/final-project:" + role + "@sha256:[0-9a-f]{64}", data["image"])
            and all(c["image"] == data["image"] for c in stages), "unexpected Job image")
    name = "source" if replay else "state"
    volume, = [v for v in pod["volumes"] if v["name"] == name]
    claim = volume["persistentVolumeClaim"]
    require(claim["claimName"] == "delta-state" and claim.get("readOnly", False) is replay, "wrong Job claim")
    require(pod["imagePullSecrets"] == [dict(name="team5-dockerhub")], "wrong Job pull secret")
    if replay:
        replay_bindings(stages[0])
    else:
        batch_bindings(template, stages)


def broker_set(value):
    require(isinstance(value, str), "missing Kafka brokers")
    hosts = [item.strip() for item in value.split(",")]
    for host in hosts:
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*|\[[0-9a-fA-F:]+\]):([0-9]{1,5})", host)
        require(match and 0 < int(match[2]) <= 65535, "invalid Kafka broker")
    return set(hosts)


CONSUMER_FIELDS = (*RUN_FIELDS, "DATA06_DECISION_ID_RETENTION_SECONDS", "DATA06_STARTING_OFFSETS_JSON")


def replay_marker(deployment):
    meta = deployment["spec"]["template"].get("metadata", {})
    return meta.get("annotations", {}).get("team5.io/replay-run")


def linked_consumer(deployment, run_id):
    marker = replay_marker(deployment)
    if marker is None:
        return False
    require(marker == run_id and bool(run_id), "stale consumer rollout")
    require_consumer_refs(deployment)
    return True


def require_consumer_refs(deployment):
    template = deployment["spec"]["template"]
    consumer, = [c for c in template["spec"]["containers"] if c["name"] == "redis-consumer"]
    for key in CONSUMER_FIELDS:
        item, = [e for e in consumer["env"] if e["name"] == key]
        ref = dict(configMapKeyRef=dict(name=RUN_MAPS[0], key=key))
        require(item == dict(name=key, valueFrom=ref), "mixed replay references")


def consumer_brokers(deployment, maps):
    require(not deployment.get("metadata", {}).get("deletionTimestamp"), "consumer is being deleted")
    consumer, = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "redis-consumer"]
    for key in RUN_FIELDS:
        item, = [e for e in consumer["env"] if e["name"] == key]
        require(any(item == dict(name=key, valueFrom=dict(configMapKeyRef=dict(name=source, key=key)))
                    for source in RUN_MAPS), "unexpected consumer run reference")
    entry, = [e for e in consumer["env"] if e["name"] == BROKERS]
    if entry == dict(name=BROKERS, valueFrom=dict(configMapKeyRef=dict(name="pipeline-config", key=BROKERS))):
        return maps["pipeline-config"][BROKERS]
    require(set(entry) == {"name", "value"}, "unexpected consumer Kafka reference")
    return entry["value"]


def run_settings(maps, run_id, evidence, *, shared_only=False):
    # Use the same run namespace as the fallback publication policy.
    require(isinstance(run_id, str) and re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", run_id)
            and run_id not in {"base", "current"} and evidence.get("replay_run_id") == run_id,
            "missing or stale Job evidence")
    run, active = [maps.get(name, {}) for name in RUN_MAPS]
    if shared_only:
        active = run
        schedule = maps["airflow-training"]
        require(schedule.get("REPLAY_FIRST_CUTOFF_UTC") == "2019-11-27T00:00:00Z"
                and schedule.get("REPLAY_INTERVAL_HOURS") == "6", "unexpected rehearsal schedule")
    require(run.get("RUN_ID") == run_id and maps.get("airflow-training", {}).get("REPLAY_RUN_ID") == run_id
            and all(run.get(k) == active.get(k) and isinstance(run.get(k), str) for k in RUN_FIELDS),
            "replay settings differ")
    topics = {run[k] for k in ("ACTION_TOPIC", "REFINED_TOPIC")}
    require(len(topics) == 2 and all(t not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.-]{1,249}", t)
                                     for t in topics), "invalid replay topics")
    try:
        speed = float(run["DATA06_REPLAY_SPEED"])
    except (TypeError, ValueError):
        raise ValueError("invalid replay speed") from None
    require(math.isfinite(speed) and 0 < speed < 18, "unsafe replay speed")


def batch_dependencies(needed, evidence, image):
    require(evidence.get("release_template") is True, "unconfirmed day-close launcher")
    redis = evidence.get("online_redis_secret", "")
    require(isinstance(redis, str) and re.fullmatch("[a-z0-9][a-z0-9.-]*", redis), "invalid online Redis reference")
    needed.setdefault(("secret", redis, False), set()).add("REDIS_URL")
    needed.setdefault(("configmap", "delta-storage", False), set()).update(
        {"DATA06_SILVER_DELTA_URI", "core-site.xml"})
    needed.setdefault(("secret", "delta-rustfs-credentials", False), set()).add("rustfs-spark.jceks")
    spark = evidence.get("spark_publisher", False)
    require(type(spark) is bool, "invalid spark_publisher evidence")
    if not spark:
        needed.setdefault(("secret", "fallback-publisher", False), set()).update({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"})
    require(re.fullmatch(r"seonghyeonjo2/final-project:daily-batch-(sha-[0-9a-f]{7}|v[0-9]+)@sha256:[0-9a-f]{64}",
                         image), "invalid day-close image")
    if ":daily-batch-v" in image:
        needed.setdefault(("configmap", "day-batch-redis-14e677942425", False), set()).update(BATCH_CODE)


def job_images(rendered, day_image=None):
    # Promotion sees previous main. Recovery and cutover check the actual target image.
    images = {app: rendered[app][0]["data"]["image"] for app in rendered.keys() & JOBS}
    if "day-close" in images and day_image is not None:
        images["day-close"] = day_image
    return images


def job_dependencies(images, maps, evidence, run_id, brokers):
    run_settings(maps, run_id, evidence)
    return checked_dependencies(images, maps, evidence, run_id, brokers)


def checked_dependencies(images, maps, evidence, run_id, brokers):
    needed = {("secret", "team5-dockerhub", False): {".dockerconfigjson"}}
    if "replay" in images:
        value = maps.get("pipeline-config", {}).get(BROKERS)
        require(broker_set(value) == broker_set(brokers), "replay and consumer brokers differ")
        require(evidence.get("workload_path") == f"releases/{run_id}/workload.parquet", "unconfirmed replay input")
    if "day-close" in images:
        batch_dependencies(needed, evidence, images["day-close"])
    return needed


def job_snapshot(rendered, maps, evidence, run_id, consumer):
    """Offline cutover uses names of keys only. Never accept a Secret object."""
    require(isinstance(evidence, dict) and set(evidence) <= {"replay_run_id", "release_template", "spark_publisher", "workload_path",
            "online_redis_secret", "delta_state_phase", "configmaps", "secret_keys"}, "unexpected Job evidence")
    require(evidence.get("delta_state_phase") == "Bound", "delta-state not bound")
    brokers = consumer_brokers(consumer, maps) if "replay" in rendered else None
    linked = consumer is not None and linked_consumer(consumer, run_id)
    run_settings(maps, run_id, evidence, shared_only=linked)
    needed = checked_dependencies(job_images(rendered), maps, evidence, run_id, brokers)

    def lookup(kind, name):
        section = "secret_keys" if kind == "secret" else "configmaps"
        keys = evidence.get(section, {}).get(name, [])
        require(type(keys) is list and all(isinstance(k, str) for k in keys), "expected key names only")
        return set(keys)

    verify(needed, lookup)


def template_dependencies(cd, images, needed):
    """Only static dependencies of a locked, idle image promotion or its revert."""
    if "replay" in images:
        from policy_checks import runtime_fields
        pipeline = runtime_fields(cd, "pipeline-config", (BROKERS,))
        brokers = consumer_brokers(cd.get("deployment", "redis-consumer"), {"pipeline-config": pipeline})
        require(broker_set(pipeline[BROKERS]) == broker_set(brokers), "replay and consumer brokers differ")
    if "day-close" in images and ":daily-batch-v" in images["day-close"]:
        needed.setdefault(("configmap", "day-batch-redis-14e677942425", False), set()).update(BATCH_CODE)


def job_inputs(cd, rendered, needed, day_image, *, templates_only=False):
    """Validate next-run resources without executing anything from the GitOps checkout."""
    jobs = rendered.keys() & JOBS
    if not jobs:
        return
    from policy_checks import runtime_fields
    from release import unique

    require(cd.kube("get", "pvc", "delta-state", "-o", "jsonpath={.status.phase}").strip() == "Bound",
            "delta-state not bound")
    images = job_images(rendered, day_image)
    if templates_only:
        return template_dependencies(cd, images, needed)
    run_id = stream_guard.expected_run("replay", cd.get)
    evidence = json.loads(os.environ.get("CD_JOB_EVIDENCE", "{}"), object_pairs_hook=unique)
    deployment = cd.get("deployment", "redis-consumer")
    linked = linked_consumer(deployment, run_id)
    require(linked or run_id == os.getenv("CD_STREAM_RUN_ID", ""), "missing replay marker")
    sources = RUN_MAPS[:1] if linked else RUN_MAPS
    maps = {name: runtime_fields(cd, name, RUN_FIELDS) for name in sources}
    fields = ("REPLAY_RUN_ID", "REPLAY_FIRST_CUTOFF_UTC", "REPLAY_INTERVAL_HOURS")
    maps["airflow-training"] = runtime_fields(cd, "airflow-training", fields if linked else fields[:1])
    brokers = None
    if "replay" in jobs:
        maps["pipeline-config"] = runtime_fields(cd, "pipeline-config", (BROKERS,))
        brokers = consumer_brokers(deployment, maps)
    run_settings(maps, run_id, evidence, shared_only=linked)
    for key, keys in checked_dependencies(images, maps, evidence, run_id, brokers).items():
        needed.setdefault(key, set()).update(keys)


class JobTarget(NamedTuple):
    day_image: str | None = None
    templates_only: bool = False


def guard(cd, repo, apps, base, revision, *, jobs=JobTarget()):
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
        needed = requirements(rendered, rules, effective_jobs=True)
        job_inputs(cd, rendered, needed, jobs.day_image, templates_only=jobs.templates_only)

        def lookup(kind, name):
            template = KEYS + (BINARY if kind == "configmap" else "")
            raw = cd.kube("get", kind, name, "--ignore-not-found", "-o", template)
            return set(raw.splitlines())

        warnings = verify(needed, lookup)
        # During rollback the running image may no longer mount the target's code.
        legacy = runtime_code.MOUNTS[runtime_code.REDIS].config
        if ("configmap", legacy, False) in needed:
            hashes = runtime_code.snapshot([cd.get("configmap", legacy)])
            require(hashes[legacy]["redis_kafka.py"] == runtime_code.legacy_digest(),
                    "Redis rollback code differs")
        recheck = partial(runtime_code.live_check, cd, tuple(rendered))
        recheck()
    except Exception as exc:
        cd.audit("batch", "reference-blocked", reason=str(exc) if type(exc) is ValueError else type(exc).__name__)
        raise RuntimeError("external reference check failed") from None
    cd.audit("batch", "references-checked", revision=revision, count=len(needed), optional=warnings)
    return recheck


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
