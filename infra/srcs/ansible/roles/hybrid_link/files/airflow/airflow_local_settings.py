"""Airflow 3.4 policy for a single task instance, never the shared DAG or pod template."""

__all__ = ["task_instance_mutation_hook"]

_TASKS = frozenset({"rec_model.train", "rec_model.compare",
                    "conversion_model.train", "conversion_model.compare"})


def task_instance_mutation_hook(task_instance, dag_run):
    if (task_instance.dag_id != "common_model_retraining" or task_instance.task_id not in _TASKS
            or dag_run is None or not isinstance(dag_run.conf, dict)
            or dag_run.conf.get("training_location") != "hybrid"):
        return

    from kubernetes.client import models as k8s

    # PodGenerator replaces the whole resources object. Preserve both other values.
    resources = k8s.V1ResourceRequirements(
        requests={"cpu": "1500m", "memory": "1Gi"}, limits={"memory": "10Gi"})
    base = k8s.V1Container(name="base", resources=resources, volume_mounts=[
        k8s.V1VolumeMount(name="hybrid-ssh", mount_path="/run/hybrid-ssh", read_only=True),
        k8s.V1VolumeMount(name="hybrid-code", mount_path="/run/airflow-hybrid", read_only=True),
    ])
    volumes = [
        k8s.V1Volume(name="hybrid-ssh", secret=k8s.V1SecretVolumeSource(secret_name="airflow-hybrid-ssh")),
        k8s.V1Volume(name="hybrid-code", config_map=k8s.V1ConfigMapVolumeSource(
            name="airflow-hybrid", items=[
                k8s.V1KeyToPath(key=name, path=name)
                for name in ("hybrid_dispatch.py", "hybrid_inputs.py", "hybrid_transfer.py")
            ])),
    ]
    pod = k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base], volumes=volumes))
    # Airflow may call this again on refresh/retry. Never mutate a shared executor_config.
    config = task_instance.executor_config or {}
    if "pod_override" in config and config["pod_override"] != pod:
        raise ValueError("Review the existing hybrid task pod override")
    task_instance.executor_config = {**config, "pod_override": pod}
