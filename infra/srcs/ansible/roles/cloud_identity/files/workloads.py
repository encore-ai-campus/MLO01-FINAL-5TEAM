"""Inspect the Web Identity portions of the review bundle without running a DAG or deploying apps."""

import ast
import re

import yaml

DEPLOYMENTS = {"backend-read": "backend", "mlflow-artifact": "mlflow",
               "live-decision": "live-spark-decision", "feedback-loader": "feedback"}
AIRFLOW = {"training-register", "model-promote", "quality-read"}
OPERATOR = {"delta-loader", "spark-decision"}
EXECUTOR = "spark.kubernetes.authenticate.executor.serviceAccountName"
VOLUME = "aws-web-identity"
MOUNT = "/var/run/secrets/aws"


def require(valid, message):
    if not valid:
        raise ValueError(message)


def read(path):
    if not path.is_file():
        raise ValueError("Missing #430 file " + path.name)
    raw = path.read_text(encoding="utf-8")
    require(not re.search(r"AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN|PROFILE)\b|rustfs|airflow-model-access",
                          raw, re.I), "Unexpected credentials in " + path.name)
    docs = list(yaml.safe_load_all(raw))
    return docs


def one(items, kind, name=None):
    found = [d for d in items if d["kind"] == kind and (not name or d["metadata"]["name"] == name)]
    require(len(found) == 1, "Missing or duplicate " + kind)
    return found[0]


def nested(docs, key):
    data, = [d["data"][key] for d in docs if d["kind"] == "ConfigMap" and key in d["data"]]
    return yaml.safe_load(data)


def check_container(container, sa):
    expected = {
        "AWS_ROLE_ARN": sa["role_arn"], "AWS_WEB_IDENTITY_TOKEN_FILE": sa["token_file"],
        "AWS_REGION": sa["region"], "AWS_DEFAULT_REGION": sa["region"],
        "AWS_STS_REGIONAL_ENDPOINTS": "regional", "AWS_EC2_METADATA_DISABLED": "true",
    }
    env = [e for e in container["env"] if e["name"] in expected]
    require(len(env) == len(expected) and {e["name"]: e["value"] for e in env} == expected,
            "Wrong AWS Web Identity environment")
    mounts = [m for m in container["volumeMounts"] if m["name"] == VOLUME or m["mountPath"] == MOUNT]
    require(mounts == [dict(name=VOLUME, mountPath=MOUNT, readOnly=True)], "Wrong AWS token mount")


def check_token(spec, sa):
    token = dict(audience=sa["audience"], expirationSeconds=3600, path="token")
    volume = dict(name=VOLUME, projected={"sources": [{"serviceAccountToken": token}]})
    require([v for v in spec["volumes"] if v["name"] == VOLUME] == [volume], "Wrong projected STS token")


def pod(spec, sa, *, api=False, executor=False):
    field = "executor_service_account" if executor else "service_account"
    require(spec["serviceAccountName"] == sa[field] and spec["automountServiceAccountToken"] is api,
            "Unexpected Pod ServiceAccount or Kubernetes token setting")
    check_token(spec, sa)
    require(spec["containers"], "Missing workload containers")
    for container in spec.get("initContainers", []) + spec["containers"]:
        check_container(container, sa)


def deployment(docs, key, sa):
    obj = one(docs, "Deployment")
    require(obj["metadata"].get("namespace", "default") == sa["namespace"], "Wrong Deployment namespace")
    spec = obj["spec"]["template"]["spec"]
    pod(spec, sa, api=key == "live-decision")
    if key == "live-decision":
        driver, = [c for c in spec["containers"] if c["name"] == "driver"]
        require(EXECUTOR + "=" + sa["executor_service_account"] in driver["args"], "Wrong live executor")
        pod(nested(docs, "decision-executor.yaml")["spec"], sa, executor=True)


def operator(docs, services):
    require(len(docs) == len(OPERATOR & services.keys()), "Wrong Spark application selection")
    for key in OPERATOR & services.keys():
        sa = services[key]
        spec = one(docs, "SparkApplication", key + "-operator")["spec"]
        require(spec["suspend"] is True and spec["driver"]["serviceAccount"] == sa["service_account"]
                and spec["sparkConf"][EXECUTOR] == sa["executor_service_account"], "Check Spark identities and suspend")
        check_token(spec, sa)
        for component in ("driver", "executor"):
            check_container(spec[component], sa)


def airflow(docs, services):
    dag = one(docs, "ConfigMap", "airflow-dag")["data"]
    for source, keys in (("common_model_retraining.py", AIRFLOW), ("replay_automation.py", {"quality-read"})):
        # The renderer embeds a literal spec dict in _cloud_task_pod. Never import the generated DAG.
        helper, = [f for f in ast.parse(dag[source]).body if isinstance(f, ast.FunctionDef)
                   and f.name == "_cloud_task_pod"]
        specs, = [ast.literal_eval(s.value.value) for s in helper.body if isinstance(s, ast.Assign)
                  and isinstance(s.value, ast.Subscript) and isinstance(s.value.value, ast.Dict)]
        require(specs.keys() == keys, "Unexpected Airflow task roles")
        for key, spec in specs.items():
            pod(spec, services[key])
    no_role(one(docs, "Deployment"))


def no_role(obj):
    text = str(obj)
    require("AWS_ROLE_ARN" not in text and VOLUME not in text, "Unexpected AWS role on scheduler or probe")


def auxiliary(folder, services):
    if "day-close" in services:
        job = nested(read(folder / "day-close.yaml"), "job.yaml")
        pod(job["spec"]["template"]["spec"], services["day-close"])
    if "redis-rebuild" in services:
        docs = read(folder / "redis-consumer.yaml")
        template = one(docs, "CronJob", "redis-db0-rebuild-template")
        pod(template["spec"]["jobTemplate"]["spec"]["template"]["spec"], services["redis-rebuild"])
        no_role(one(docs, "CronJob", "redis-db0-recovery"))
    if (folder / "airflow-task.yaml").exists():
        require(AIRFLOW <= services.keys() and "day-close" in services, "Unexpected daily task")
        pod(nested(read(folder / "airflow-task.yaml"), "daily-task.yaml")["spec"], services["day-close"])


def validate(folder, services):
    for key, name in DEPLOYMENTS.items():
        if key in services:
            deployment(read(folder / (name + ".yaml")), key, services[key])
    if services.keys() & OPERATOR:
        operator(read(folder / "spark-operator.yaml"), services)
    if AIRFLOW <= services.keys():
        airflow(read(folder / "airflow.yaml"), services)
    auxiliary(folder, services)
    patch = folder / "patches/ebs-csi-controller.patch.yaml"
    if "ebs-csi-controller" in services:
        doc, = read(patch)
        require(doc["kind"] == "Deployment" and doc["metadata"] == dict(
            namespace="kube-system", name="ebs-csi-controller"), "Wrong CSI patch target")
        spec = doc["spec"]["template"]["spec"]
        require([c["name"] for c in spec["containers"]] == ["ebs-plugin"], "Wrong CSI container")
        pod(spec, services["ebs-csi-controller"], api=True)
    else:
        require(not patch.exists(), "Stale CSI patch")
