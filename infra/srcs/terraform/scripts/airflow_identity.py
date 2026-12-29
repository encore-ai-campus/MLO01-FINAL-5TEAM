"""Render task-specific Web Identity and PostgreSQL access for KubernetesExecutor."""

import ast
from textwrap import indent

from scripts.web_identity import bind_pod

# prepare writes cutoff claims, register publishes trials, apply promotes or rolls back.
_TRAINING = """if os.environ.get("AIRFLOW__CORE__EXECUTOR") == "KubernetesExecutor":
    def _relations_pod():
        from kubernetes.client import models as k8s

        key = "REC_POSTGRES_DSN"
        ref = k8s.V1SecretKeySelector(name="airflow-model-db", key=key, optional=False)
        dsn = k8s.V1EnvVar(name=key, value_from=k8s.V1EnvVarSource(secret_key_ref=ref))
        base = k8s.V1Container(name="base", env=[dsn])
        return k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base]))

    def _bind_task(dag, task_id, pod):
        target = dag.get_task(task_id)
        if "pod_override" in target.executor_config:
            raise ValueError(f"Review existing pod_override for {target.task_id}")
        target.executor_config = {**target.executor_config, "pod_override": pod}

    _bind_task(common_model_retraining, "rec_model.relations", _relations_pod())
    _bind_task(common_model_retraining, "quality", _cloud_task_pod("quality-read"))
    _bind_task(performance_decline_retraining, "forward_validated_request", _cloud_task_pod("quality-read"))
    for model in ("rec_model", "conversion_model"):
        _bind_task(common_model_retraining, f"{model}.prepare", _cloud_task_pod("training-register"))
        _bind_task(common_model_retraining, f"{model}.register", _cloud_task_pod("training-register"))
        _bind_task(common_model_retraining, f"{model}.apply", _cloud_task_pod("model-promote"))
"""

# Retain the replay Redis environment and the daily worker's separate pod template.
_REPLAY = """if not daily and os.environ.get("AIRFLOW__CORE__EXECUTOR") == "KubernetesExecutor":
    override = _cloud_task_pod("quality-read")
    identity = override.spec.containers[0]
    base.env.extend(identity.env)
    base.volume_mounts.extend(identity.volume_mounts)
    override.spec.containers = [base]
    override.spec.volumes = volumes + override.spec.volumes
    config["pod_override"] = override
"""

# Only public role metadata is embedded. Kubernetes creates and rotates the token.
_POD = """def _cloud_task_pod(role):
    from kubernetes.client import models as k8s

    spec = __SPECS__[role]
    base, = spec["containers"]
    mount, = base["volumeMounts"]
    volume, = spec["volumes"]
    source, = volume["projected"]["sources"]
    token = source["serviceAccountToken"]
    projection = k8s.V1ServiceAccountTokenProjection(
        audience=token["audience"], expiration_seconds=token["expirationSeconds"], path=token["path"]
    )
    return k8s.V1Pod(spec=k8s.V1PodSpec(
        service_account_name=spec["serviceAccountName"],
        automount_service_account_token=spec["automountServiceAccountToken"],
        containers=[k8s.V1Container(
            name="base", env=[k8s.V1EnvVar(**entry) for entry in base["env"]],
            volume_mounts=[k8s.V1VolumeMount(
                name=mount["name"], mount_path=mount["mountPath"], read_only=mount["readOnly"]
            )],
        )],
        volumes=[k8s.V1Volume(
            name=volume["name"], projected=k8s.V1ProjectedVolumeSource(
                sources=[k8s.V1VolumeProjection(service_account_token=projection)]
            )
        )],
    ))
"""


def _helper(accounts, roles):
    specs = {}
    for role in roles:
        spec = {"containers": [{"name": "base"}]}
        bind_pod(spec, accounts[role])
        specs[role] = spec
    return _POD.replace("__SPECS__", repr(specs))


def _single(nodes):
    if len(nodes) != 1:
        raise ValueError(
            "Airflow base changed: review executor task identity overrides"
        )
    return nodes[0]


def _function(tree, name):
    return _single(
        [
            stmt
            for stmt in tree.body
            if isinstance(stmt, ast.FunctionDef) and stmt.name == name
        ]
    )


def cloud_dag(source: str, accounts: dict) -> str:
    """Remove the static Secret override and replace only the task authentication block."""
    tree = ast.parse(source)
    old = _function(tree, "registration_pod")
    guard = _single(
        [
            stmt
            for stmt in tree.body
            if isinstance(stmt, ast.If)
            and any(
                isinstance(item, ast.Constant) and item.value == "MODEL_STORAGE_AUTH"
                for item in ast.walk(stmt.test)
            )
        ]
    )
    if old.end_lineno >= guard.lineno:
        raise ValueError("Unexpected registration override order")
    helper = _helper(accounts, ("quality-read", "training-register", "model-promote"))
    lines = source.splitlines(keepends=True)
    lines[guard.lineno - 1 : guard.end_lineno] = [_TRAINING]
    lines[old.lineno - 1 : old.end_lineno] = [helper]
    result = "".join(lines)
    if any(
        name in result
        for name in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "registration_pod",
            "instance-profile",
        )
    ):
        raise ValueError("Unexpected legacy credentials in rendered Airflow DAG")
    return result


def cloud_replay_dag(source: str, accounts: dict) -> str:
    """Bind read-only audit access to trigger_training. The daily template owns close_day."""
    worker = _function(ast.parse(source), "worker")
    ret = _single([stmt for stmt in worker.body if isinstance(stmt, ast.Return)])
    if not isinstance(ret.value, ast.Name) or ret.value.id != "config":
        raise ValueError("Unexpected replay worker config")
    lines = source.splitlines(keepends=True)
    lines.insert(ret.lineno - 1, indent(_REPLAY, " " * ret.col_offset))
    lines.insert(worker.lineno - 1, _helper(accounts, ("quality-read",)) + "\n\n")
    return "".join(lines)
