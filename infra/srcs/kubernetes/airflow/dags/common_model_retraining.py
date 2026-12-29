import os
import re
from datetime import datetime, timedelta, timezone

from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.sdk import DAG
from airflow.sdk.exceptions import AirflowRescheduleException, AirflowSkipException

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


def checked_quality(spec):
    """Compare the paired evidence with the audit and this worker's policy."""
    import boto3

    from ml.retraining.cutoff_inputs import checked_pair, per_cutoff
    from ml.retraining.quality_inputs import load_quality_audit
    from ml.retraining.steps import load_targets, validate_quality_audit

    audit = load_quality_audit(boto3.client("s3"), os.environ["MODEL_BUCKET"], spec)
    if per_cutoff(spec):
        if spec["run_id"] == spec["replay_run_id"]:
            raise ValueError("A cutoff audit must use the training run ID, separate from the replay ID")
        validate_quality_audit(audit, spec["run_id"], spec["snapshot_id"])
        checked_pair(spec, audit=audit, targets=load_targets())
    return audit


common_model_retraining: DAG = configured_dag(os.environ["MLO_TRAINING_WORKER"])
common_model_retraining.get_task("quality").python_callable = checked_quality


class ForwardPerformanceDecline(TriggerDagRunOperator):
    def execute(self, context):
        try:
            os.stat("/opt/airflow/shared/.ml-image-release")
        except FileNotFoundError:
            pass
        else:
            # Keep the request queued for a retry instead of losing an accepted delivery.
            raise AirflowRescheduleException(datetime.now(timezone.utc) + timedelta(seconds=30))

        from ml.retraining.performance_start import TRIGGER, performance_gate
        from ml.retraining.steps import load_targets

        run = context["dag_run"]
        spec = run.conf
        if (not isinstance(spec, dict) or spec.get("trigger") != TRIGGER
                or spec.get("input_mode") != "cutoff_manifests"
                or not isinstance(spec.get("models"), dict)
                or set(spec["models"]) != {"rec_model", "conversion_model"}
                or not isinstance(spec.get("run_id"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", spec["run_id"])
                or run.run_id != spec["run_id"]):
            raise ValueError("Expected an ML-validated performance request with the same run ID")

        decision = performance_gate(spec, load_targets())
        if not decision["trigger"]:
            raise AirflowSkipException(f"Performance policy did not trigger: {decision['reason']}")
        checked_quality(spec)
        self.trigger_run_id = spec["run_id"]
        self.conf = spec
        return super().execute(context)


with DAG(
    dag_id="performance_decline_retraining",
    schedule=None,
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    start_date=datetime(2019, 11, 1, tzinfo=timezone.utc),
    tags=["retraining"],
) as performance_decline_retraining:
    ForwardPerformanceDecline(
        task_id="forward_validated_request",
        trigger_dag_id=common_model_retraining.dag_id,
        reset_dag_run=False,
        skip_when_already_exists=True,
        fail_when_dag_is_paused=True,
        wait_for_completion=False,
        openlineage_inject_parent_info=False,
    )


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
if (
    os.environ.get("AIRFLOW__CORE__EXECUTOR") == "KubernetesExecutor"
    and os.environ.get("MODEL_STORAGE_AUTH") != "instance-profile"
):
    for model in ("rec_model", "conversion_model"):
        for stage in ("register", "apply"):
            target = common_model_retraining.get_task(f"{model}.{stage}")
            if "pod_override" in target.executor_config:
                raise ValueError(f"Review existing pod_override for {target.task_id}")
            target.executor_config = {**target.executor_config, "pod_override": registration_pod()}

# retry_policy stops validation and authorization errors with AirflowFailException.
# apply retains its own publication and rollback policy (2 retries, 10 seconds).
for task_id in ("rec_model.relations", "rec_model.register", "conversion_model.register"):
    target = common_model_retraining.get_task(task_id)
    target.retries = 2
    target.retry_delay = timedelta(seconds=45)
