"""Render cloud-only resources from local Kustomize bases and Terraform outputs. No cluster access."""

import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from scripts.airflow_identity import cloud_dag, cloud_replay_dag
from scripts.doctor import frontend_image
from scripts.identity_bridge import CSI, SPARK, load_binding
from scripts.web_identity import (
    bind_pod,
    bind_spark,
    csi_patch,
    service_accounts,
)

ROOT = Path(__file__).resolve().parents[1] / "../kubernetes"
GENERATED = Path(__file__).resolve().parents[1] / "generated"
REGION = "ap-northeast-2"
ENDPOINT = f"https://s3.{REGION}.amazonaws.com"
OLD_SECRETS = {"airflow-model-access", "fallback-publisher"}
OLD_MOUNTS = {"rustfs-credentials", "spark-credentials", "backup-discord"}
OLD_KEYS = {
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SESSION_TOKEN",
    "AWS_EC2_METADATA_DISABLED",
}
AIRFLOW = {"quality-read", "training-register", "model-promote"}
SOURCES = {
    "backend": "backend-read",
    "mlflow": "mlflow-artifact",
    "day-close": "day-close",
    "feedback/deployment.yaml": "feedback-loader",
    "redis-consumer/recovery-db0-cronjob.yaml": "redis-rebuild",
}
OPERATOR = {
    "delta-loader-operator": "delta-loader",
    "spark-decision-operator": "spark-decision",
}


def resources(source):
    path = ROOT / source
    if path.is_file():
        raw = path.read_bytes()
    else:
        raw = subprocess.check_output(["kubectl", "kustomize", str(path)])
    return [doc for doc in yaml.safe_load_all(raw) if doc]


def hadoop():
    properties = {
        "fs.s3a.endpoint": ENDPOINT,
        "fs.s3a.endpoint.region": REGION,
        "fs.s3a.connection.ssl.enabled": "true",
        "fs.s3a.path.style.access": "false",
        "fs.s3a.aws.credentials.provider": "software.amazon.awssdk.auth.credentials.WebIdentityTokenFileCredentialsProvider",
    }
    tags = [
        f"  <property><name>{k}</name><value>{v}</value></property>"
        for k, v in properties.items()
    ]
    return "\n".join(["<configuration>", *tags, "</configuration>"])


def transform_list(items, context):
    result = []
    for item in items:
        if isinstance(item, dict):
            if item.get("name") in OLD_MOUNTS | OLD_KEYS:
                continue
            if item.get("secretRef", {}).get("name") in OLD_SECRETS:
                continue
        if isinstance(item, str) and item.startswith(
            "spark.kubernetes.executor.secrets.delta-rustfs"
        ):
            if not result or result.pop() != "--conf":
                raise ValueError("Unexpected Spark arguments")
            continue
        result.append(transform(item, context))
    return result


def transform(value, context):
    if isinstance(value, list):
        return transform_list(value, context)
    if isinstance(value, dict):
        result = {key: transform(val, context) for key, val in value.items()}
        if result.get("name") in ("FALLBACK_ENDPOINT_URL", "MLFLOW_S3_ENDPOINT_URL"):
            result["value"] = ENDPOINT
        if result.get("name") == "AWS_DEFAULT_REGION":
            result["value"] = REGION
        return result
    if isinstance(value, str) and re.fullmatch(r"(?:[\d.]+:9092,?)+", value):
        return context["kafka"]
    if isinstance(value, str):
        return value.replace("team5-shop-test", context["bucket"])
    return value


def _cloud_template(key, text, context):
    doc = transform(yaml.safe_load(text), context)
    accounts = context["accounts"]
    if key == "job.yaml":
        bind_pod(doc["spec"]["template"]["spec"], accounts["day-close"])
    elif key == "daily-task.yaml":
        bind_pod(doc["spec"], accounts["day-close"])
    return yaml.safe_dump(doc, sort_keys=False)


def storage_config(doc, context):
    name = doc["metadata"]["name"]
    data = doc.get("data", {})
    if name == "delta-storage":
        data["core-site.xml"] = hadoop()
    if name.startswith("backend-runtime-"):
        data.update(
            CONVERSION_S3_ENDPOINT_URL=ENDPOINT,
            REC_BUNDLE_BUCKET=context["bucket"],
            REC_S3_ENDPOINT_URL=ENDPOINT,
            AWS_DEFAULT_REGION=REGION,
            AWS_EC2_METADATA_DISABLED="true",
            REC_FALLBACK_LIVE_RUN_ID=context["live_run"],
        )
    if name == "airflow-training":
        data.update(
            AWS_ENDPOINT_URL_S3=ENDPOINT,
            AWS_DEFAULT_REGION=REGION,
            MODEL_STORAGE_AUTH="web-identity",
            REPLAY_RUN_ID=context["scope"]["run"],
        )
    if name == "airflow-dag":
        del data["rustfs_d_backup_daily.py"]
        for dag, converter in (
            ("common_model_retraining.py", cloud_dag),
            ("replay_automation.py", cloud_replay_dag),
        ):
            data[dag] = converter(data[dag], context["accounts"])
    for key in (
        "pod_template_file.yaml",
        "job.yaml",
        "daily-task.yaml",
    ):
        if key in data:
            data[key] = _cloud_template(key, data[key], context)
    return transform(doc, context)


def _set_run(container, scope):
    env = container.get("env", [])
    for item in env:
        if item["name"] == "RUN_ID":
            item.pop("valueFrom", None)
            item["value"] = scope["run"]


def _bind_workload(doc, role, context):
    account = context["accounts"][role]
    scope = context["scope"]
    name = doc["metadata"]["name"]
    if doc["kind"] == "Deployment":
        spec = doc["spec"]["template"]["spec"]
        bind_pod(spec, account)
        if role == "feedback-loader":
            driver = spec["containers"][0]
            command = driver["command"]
            command[command.index("--run-id") + 1] = scope["feedback_run"]
            root = next(
                e for e in driver["env"] if e["name"] == "DATA06_CHECKPOINT_ROOT"
            )
            root["value"] = (
                root["value"].rsplit("/", 1)[0] + "/" + scope["feedback_checkpoint"]
            )
    elif doc["kind"] == "CronJob" and name == "redis-db0-rebuild-template":
        spec = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        bind_pod(spec, account)
        spec["containers"][0]["env"].append({"name": "RUN_ID", "value": scope["run"]})
    return doc


def _operator(context):
    jobs = []
    for doc in resources("spark-operator/streaming"):
        role = OPERATOR[doc["metadata"]["name"]]
        if role not in context["accounts"]:
            continue
        job = storage_config(doc, context)
        _set_run(job["spec"]["driver"], context["scope"])
        bind_spark(job["spec"], context["accounts"][role])
        jobs.append(job)
    return jobs


def conversion_worker(kafka):
    [deployment] = resources("conversion-request-worker/deployment.yaml")
    [worker] = deployment["spec"]["template"]["spec"]["containers"]
    # GitOps apps/conversion-request-worker, with Cloud broker addresses.
    worker["image"] = (
        "seonghyeonjo2/final-project:conversion-worker-sha-7c986e8"
        "@sha256:61cee3a9b4699d2ad39de5c7a9f967766842fd9b1d033a6a33de1f566b0db900"
    )
    settings = {
        "KAFKA_BOOTSTRAP_SERVERS": kafka,
        "CONVERSION_API_URL": "http://backend/internal/conversion-predictions",
        "CONVERSION_WORKER_TOPIC": "rec_conversion_request",
        "CONVERSION_WORKER_FAILED_TOPIC": "rec_conversion_request_failed",
        "CONVERSION_WORKER_GROUP_ID": "rec_conversion_request",
    }
    worker["env"] = [{"name": key, "value": value} for key, value in settings.items()]
    return deployment


def _workloads(context):
    accounts = context["accounts"]
    if accounts.keys() & (SPARK | {"feedback-loader", "day-close", "redis-rebuild"}):
        yield (
            "delta",
            [storage_config(doc, context) for doc in resources("delta/storage.yaml")],
        )
    if accounts.keys() & set(OPERATOR.values()):
        yield "spark-operator", _operator(context)
    for src, role in SOURCES.items():
        if role in accounts:
            yield (
                src.split("/")[0],
                [
                    _bind_workload(storage_config(doc, context), role, context)
                    for doc in resources(src)
                ],
            )
    if "backend-read" in accounts:
        yield "conversion-request-worker", [conversion_worker(context["kafka"])]
    if AIRFLOW <= accounts.keys():
        yield "airflow", [storage_config(doc, context) for doc in resources("airflow")]
        if (image := os.getenv("CLOUD_DAILY_IMAGE")) and "day-close" in accounts:
            yield "airflow-task", [daily_release(context, image)]
    elif accounts.keys() & AIRFLOW:
        print(
            "Skipping Airflow. Missing roles:",
            sorted(AIRFLOW - accounts.keys()),
            file=sys.stderr,
        )


def cloud_brokers(outputs):
    nodes = outputs["instances"]["value"]
    brokers = [
        str(ipaddress.IPv4Address(n["private_ip"])) + ":9092"
        for _, n in sorted(nodes.items())
        if n["role"] == "kafka"
    ]
    if len(brokers) != 3 or len(set(brokers)) != 3:
        raise ValueError("Expected three Kafka brokers")
    return ",".join(brokers)


def live_decision(run, kafka):
    # The direct Redis stage also validates this ID in refined.py.
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,232}", run):
        raise ValueError("Invalid Cloud Live Decision run ID")
    [deployment] = resources("overlays/cloud/live-decision.yaml")
    [worker] = deployment["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item for item in worker["env"]}
    env["RUN_ID"]["value"] = run
    env["KAFKA_BOOTSTRAP_SERVERS"]["value"] = kafka
    return deployment


def live_redis_consumer(decision):
    [deployment] = resources("overlays/cloud/live-redis-consumer.yaml")
    [consumer] = deployment["spec"]["template"]["spec"]["containers"]
    [producer] = decision["spec"]["template"]["spec"]["containers"]
    shared = {item["name"]: item["value"] for item in producer["env"]}
    for key in (
        "RUN_ID",
        "ACTION_TOPIC",
        "REFINED_TOPIC",
        "DATA06_DECISION_ID_RETENTION_SECONDS",
        "KAFKA_BOOTSTRAP_SERVERS",
    ):
        consumer["env"].append({"name": key, "value": shared[key]})
    return deployment


def cloud_frontend(domain):
    if not re.fullmatch(r"[a-z0-9-]+\.cloudfront\.net", domain):
        raise ValueError("Expected the deployed CloudFront hostname")
    viewer = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "cloud-viewer"},
        "data": {"hosts": f"{domain},localhost,127.0.0.1"},
    }
    image = frontend_image(os.environ)
    frontend = resources("overlays/cloud/frontend")
    [deployment] = [
        doc
        for doc in frontend
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "frontend"
    ]
    pod = deployment["spec"]["template"]["spec"]
    for group, name in (("containers", "django"), ("initContainers", "copy-static")):
        matches = [item for item in pod.get(group, []) if item["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"Expected one frontend {group} entry named {name}")
        matches[0]["image"] = image
    return [viewer, *frontend]


def render(outputs, binding=None):
    yield "frontend", cloud_frontend(outputs["domain"]["value"])
    # Reuse only the PVC. The base scrape jobs contain on-premise addresses.
    [claim] = [
        doc
        for doc in resources("prometheus/components.yaml")
        if doc["kind"] == "PersistentVolumeClaim"
        and doc["metadata"]["name"] == "prometheus-data"
    ]
    [storage_class] = resources("overlays/cloud/prometheus-storage.yaml")
    claim["spec"]["storageClassName"] = storage_class["metadata"]["name"]
    yield "prometheus-storage", [storage_class, claim]
    # Kafka-only. An explicit live run can also be rendered before IAM setup.
    live_run = os.getenv("CLOUD_LIVE_RUN_ID") or (
        binding[1]["run"] if binding else None
    )
    kafka = cloud_brokers(outputs) if live_run or binding else None
    if live_run:
        decision = live_decision(live_run, kafka)
        yield "live-decision", [decision]
        yield "live-redis-consumer", [live_redis_consumer(decision)]
    storage = outputs["storage"]["value"]
    if not storage["bucket"]:
        print("No S3 bucket attached. Skipping S3 workloads.", file=sys.stderr)
        return
    if not binding:
        print(
            "No IAM binding yet. Publish JWKS, verify the issuer and run setup --identity before S3 workloads.",
            file=sys.stderr,
        )
        return
    if storage["region"] != REGION or not re.fullmatch(
        r"[a-z0-9-]{3,63}", storage["bucket"]
    ):
        raise ValueError("Invalid cloud storage")
    accounts, scope = binding
    if sas := list(service_accounts(accounts)):
        yield "service-accounts", sas
    if CSI in accounts:
        yield "ebs-csi-controller.patch", [csi_patch(accounts[CSI])]
    yield from _workloads(
        {
            "kafka": kafka,
            "live_run": live_run,
            "bucket": storage["bucket"],
            "accounts": accounts,
            "scope": scope,
        }
    )


def daily_release(context, image):
    if not re.fullmatch(r"[\w./:-]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("Use the approved CI daily task image including its digest")
    release = storage_config(resources("airflow/task")[0], context)
    data = release["data"]
    data["image"] = image
    data["daily-task.yaml"] = data["daily-task.yaml"].replace("__TASK_IMAGE__", image)
    return release


def main():
    manifests = {}
    outputs = json.load(sys.stdin)
    bucket = outputs["storage"]["value"]["bucket"]
    binding = (
        load_binding(os.environ["TF_VAR_account_id"], bucket, os.environ)
        if bucket
        else None
    )
    for name, docs in render(outputs, binding):
        text = yaml.safe_dump_all(docs, sort_keys=False, allow_unicode=True)
        if re.search(
            r"rustfs|team5-shop-test|:9000\b|airflow-model-access|__TASK_IMAGE__|instance-profile|IAMInstanceCredentialsProvider|AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN)",
            text,
            re.IGNORECASE,
        ):
            raise ValueError(f"Unexpected local storage settings in {name}")
        manifests[name] = text
    # Never mix old S3 workload files into a later render without S3.
    GENERATED.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="cloud-", dir=GENERATED))
    for name, text in manifests.items():
        folder = out / "patches" if name.endswith(".patch") else out
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    print("Rendered for review only:", out, *manifests)


if __name__ == "__main__":
    main()
