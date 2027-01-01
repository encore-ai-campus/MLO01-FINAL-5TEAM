"""Render only native cloud credentials. Keep values out of argv, files and output."""

import base64
import json
import subprocess
import sys
from urllib.parse import quote


OWNER = {"app.kubernetes.io/managed-by": "team5-cloud-secrets"}
APP_KEYS = {
    "dockerhub_username", "dockerhub_read_token", "django_secret_key", "recommendation_token",
    "airflow_fernet_key", "airflow_jwt_secret", "airflow_api_secret_key",
    "airflow_admin_password", "grafana_admin_password",
}
DB_USERS = ("rec_web", "rec_api", "rec_writer", "airflow_svc", "mlflow")


def validate(config):
    app = config["app"]
    if not isinstance(app, dict) or app.keys() != APP_KEYS:
        raise ValueError("Check cloud_app_secrets keys")
    credentials = [config["redis_password"], *app.values(), *(config["db"].get(user) for user in DB_USERS)]
    if any(not isinstance(value, str) or not value.strip() or "\x00" in value for value in credentials):
        raise ValueError("Missing or invalid credential")
    for key in ("dockerhub_username", "dockerhub_read_token", "recommendation_token"):
        if not all("!" <= char <= "~" for char in app[key]):
            raise ValueError("Registry and service credentials require visible ASCII")
    if ":" in app["dockerhub_username"]:
        raise ValueError("Invalid Docker Hub username")
    fernet = app["airflow_fernet_key"]
    raw = base64.urlsafe_b64decode(fernet)
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode() != fernet:
        raise ValueError("Invalid Airflow Fernet key")
    if app["airflow_jwt_secret"] == app["airflow_api_secret_key"]:
        raise ValueError("Supply independent Airflow API and JWT secrets")


def encode(value):
    return base64.b64encode(value.encode()).decode("ascii")


def secret(name, fields, namespace="default", kind="Opaque"):
    return {
        "apiVersion": "v1", "kind": "Secret", "type": kind,
        "metadata": {"namespace": namespace, "name": name, "labels": OWNER.copy()},
        "data": {key: encode(value) for key, value in fields.items()},
    }


def postgres(config, user, database="team5_shop", driver=None):
    password = quote(config["db"][user], safe="")
    endpoints = [f"{host}:{config['port']}" for host in config["hosts"]]
    # SQLAlchemy parses each host:port from a separate query argument.
    if driver:
        hosts = "&".join("host=" + endpoint for endpoint in endpoints)
        return f"postgresql+{driver}://{user}:{password}@/{database}?{hosts}&target_session_attrs=read-write"
    return f"postgresql://{user}:{password}@{','.join(endpoints)}/{database}?target_session_attrs=read-write"


def serving(config):
    redis = f"redis://:{quote(config['redis_password'], safe='')}@{config['redis_host']}:{config['redis_port']}/0"
    brokers = ",".join(f"{host}:9092" for host in config["kafka_hosts"])
    api_dsn = postgres(config, "rec_api")
    front = secret("frontend-env", {
        "DJANGO_SECRET_KEY": config["app"]["django_secret_key"],
        "POSTGRES_DB": "team5_shop", "POSTGRES_USER": "rec_web",
        "POSTGRES_PASSWORD": config["db"]["rec_web"],
        "POSTGRES_HOST": ",".join(config["hosts"]), "POSTGRES_PORT": str(config["port"]),
        "POSTGRES_TARGET_SESSION_ATTRS": "read-write",
        "REDIS_URL": redis, "KAFKA_BOOTSTRAP_SERVERS": brokers,
    })
    # #430 provides viewer hosts and S3 bucket/region/endpoint via ConfigMaps.
    backend = secret("backend-env", {
        "REC_FEATURE_REDIS_URL": redis, "KAFKA_BOOTSTRAP_SERVERS": brokers,
        "REC_RELATION_DSN": api_dsn, "CONVERSION_DATABASE_DSN": api_dsn,
        "REC_CURRENT_KEY": "models/retraining/rec_model/current.json",
    })
    return front, backend


def manifests(config):
    validate(config)
    app = config["app"]
    auth = encode(app["dockerhub_username"] + ":" + app["dockerhub_read_token"])
    registry = {"auths": {"https://index.docker.io/v1/": {"auth": auth}}}
    return [
        secret("team5-dockerhub", {".dockerconfigjson": json.dumps(registry)},
               kind="kubernetes.io/dockerconfigjson"),
        *serving(config),
        secret("recommendation-token", {"recommendation_token": app["recommendation_token"]}),
        secret("mlflow-env", {"MLFLOW_BACKEND_STORE_URI": postgres(config, "mlflow", "mlflow", "psycopg")}),
        secret("airflow-metadata", {
            "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": postgres(config, "airflow_svc", "airflow", "psycopg2"),
            "AIRFLOW__CORE__FERNET_KEY": app["airflow_fernet_key"],
            "AIRFLOW__API_AUTH__JWT_SECRET": app["airflow_jwt_secret"],
            "AIRFLOW__API__SECRET_KEY": app["airflow_api_secret_key"],
        }),
        secret("airflow-login", {"passwords.json": json.dumps({"admin": app["airflow_admin_password"]})}),
        secret("airflow-model-db", {"REC_POSTGRES_DSN": postgres(config, "rec_writer")}),
        secret("grafana-admin", {"admin-password": app["grafana_admin_password"]}, namespace="kube-system"),
    ]


def kubectl(action, obj):
    meta = obj["metadata"]
    args = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "-n", meta["namespace"], action]
    if action == "get":
        args.extend(["secret", meta["name"], "--ignore-not-found", "-o", "json"])
    else:
        args.extend(["-f", "-"])
    result = subprocess.run(args, input=None if action == "get" else json.dumps(obj), text=True,
                            capture_output=True, check=True, timeout=30)
    if action == "get" and result.stdout.strip():
        return json.loads(result.stdout)
    return None


def matches(current, desired):
    if current is None:
        return False
    meta = current["metadata"]
    if (not OWNER.items() <= meta.get("labels", {}).items() or meta.get("ownerReferences")
            or current["type"] != desired["type"] or current.get("data", {}).keys() != desired["data"].keys()):
        raise ValueError("Refusing a foreign or incompatible Secret")
    return current["data"] == desired["data"]


def plan(desired):
    current = kubectl("get", desired)
    if matches(current, desired):
        return None
    if current is None:
        return "create", desired
    # Resource version prevents overwriting a concurrent change.
    if current.get("immutable") or not current["metadata"].get("resourceVersion"):
        raise ValueError("Cannot update this Secret")
    return "replace", dict(current, data=desired["data"])


def reconcile(mode, batch):
    if mode == "contract":
        return "validated"
    # Inspect the entire set before the first write, including kube-system.
    actions = [change for obj in batch if (change := plan(obj))]
    if not actions:
        return "unchanged"
    if mode == "preflight":
        return "pending"
    if mode != "apply":
        raise ValueError("Missing or mismatched cloud Secrets")
    for action, obj in actions:
        kubectl(action, obj)
        if not matches(kubectl("get", obj), obj):
            raise ValueError("Secret verification failed")
    return "changed"


if __name__ == "__main__":
    print(reconcile(sys.argv[1], manifests(json.load(sys.stdin))))
