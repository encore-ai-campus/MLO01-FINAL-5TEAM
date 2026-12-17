import os
from datetime import timedelta

from airflow.sdk import DAG

from mlops.retraining_dag import configured_dag


def registration_pod():
    """Override only the object store keys from the base pod's envFrom."""
    from kubernetes.client import models as k8s

    keys = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
    env = [
        k8s.V1EnvVar(
            name=key,
            value_from=k8s.V1EnvVarSource(
                secret_key_ref=k8s.V1SecretKeySelector(name="mlflow-env", key=key)
            ),
        )
        for key in keys
    ]
    return k8s.V1Pod(spec=k8s.V1PodSpec(containers=[k8s.V1Container(name="base", env=env)]))


common_model_retraining: DAG = configured_dag(os.environ["MLO_TRAINING_WORKER"])


# Gate new workers before they can use ML code during an image change.
def wait_for_ml_release(context):
    from datetime import datetime, timezone
    from airflow.sdk.exceptions import AirflowRescheduleException

    try:
        os.stat("/opt/airflow/shared/.ml-image-release")
    except FileNotFoundError:
        return
    raise AirflowRescheduleException(datetime.now(timezone.utc) + timedelta(seconds=30))


# The task runner loads the DAG in the worker. Do not store a lock in the DAG definition.
common_model_retraining.get_task("request").pre_execute = wait_for_ml_release

# Only the control pods create task pods. Local runs and worker reparses need no override.
if os.environ.get("AIRFLOW__CORE__EXECUTOR") == "KubernetesExecutor":
    for model in ("rec_model", "conversion_model"):
        for stage in ("register", "apply"):
            target = common_model_retraining.get_task(f"{model}.{stage}")
            if "pod_override" in target.executor_config:
                raise ValueError(f"Review existing pod_override for {target.task_id}")
            target.executor_config = {**target.executor_config, "pod_override": registration_pod()}

# retry_policy stops validation and authorization errors with AirflowFailException.
# apply retains its own publication and rollback policy (2 retries, 10 seconds).
relations = common_model_retraining.get_task("rec_model.relations")
relations.retries = 2
relations.retry_delay = timedelta(seconds=45)
for model in ("rec_model", "conversion_model"):
    common_model_retraining.get_task(f"{model}.register").retries = 0
