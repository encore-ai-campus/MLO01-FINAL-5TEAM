"""Airflow 3.4 policy for a single task instance, never the shared DAG or pod template."""

__all__ = ["task_instance_mutation_hook"]

_TASKS = frozenset({"rec_model.train", "rec_model.compare",
                    "conversion_model.train", "conversion_model.compare"})
_POWER = frozenset({"hybrid_start", "hybrid_stop"})


def _volumes(k8s, task_id):
    power = task_id in _POWER
    secrets = ["hybrid-control", "hybrid-aws"] if power else []
    if task_id != "hybrid_stop":
        secrets.append("hybrid-ssh")
    files = (("power.py", "lifecycle.py") if power
             else ("hybrid_dispatch.py", "hybrid_inputs.py", "hybrid_transfer.py"))
    source = k8s.V1ConfigMapVolumeSource(name="airflow-hybrid-power" if power else "airflow-hybrid",
                                         items=[k8s.V1KeyToPath(key=name, path=name) for name in files])
    volumes = [k8s.V1Volume(name=name, secret=k8s.V1SecretVolumeSource(secret_name="airflow-" + name))
               for name in secrets]
    mounts = [k8s.V1VolumeMount(name=name, mount_path="/run/" + name, read_only=True) for name in secrets]
    volumes.append(k8s.V1Volume(name="hybrid-code", config_map=source))
    mounts.append(k8s.V1VolumeMount(name="hybrid-code", mount_path="/run/airflow-hybrid", read_only=True))
    return volumes, mounts


def task_instance_mutation_hook(task_instance, dag_run):
    if (task_instance.dag_id != "common_model_retraining" or task_instance.task_id not in _TASKS | _POWER
            or dag_run is None or not isinstance(dag_run.conf, dict)
            or dag_run.conf.get("training_location") != "hybrid"):
        return

    from kubernetes.client import models as k8s

    # PodGenerator replaces the whole resources object. Preserve both other values.
    resources = k8s.V1ResourceRequirements(
        requests={"cpu": "1500m", "memory": "1Gi"}, limits={"memory": "10Gi"})
    volumes, mounts = _volumes(k8s, task_instance.task_id)
    base = k8s.V1Container(name="base", resources=resources, volume_mounts=mounts)
    pod = k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base], volumes=volumes))
    # Airflow may call this again on refresh/retry. Never mutate a shared executor_config.
    config = task_instance.executor_config or {}
    if "pod_override" in config and config["pod_override"] != pod:
        raise ValueError("Review the existing hybrid task pod override")
    task_instance.executor_config = {**config, "pod_override": pod}
