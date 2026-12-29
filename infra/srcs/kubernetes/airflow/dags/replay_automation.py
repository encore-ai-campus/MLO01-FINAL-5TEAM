"""Watch replay time and dispatch the shared training DAG from validated ML inputs."""
from contextlib import contextmanager
import os
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from airflow.sdk.exceptions import AirflowSkipException
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.sdk import DAG, get_current_context, task
from kubernetes.client import models as k8s


@contextmanager
def replay_services(*, daily=False):
    # Parser and scheduler do not need Redis, S3 credentials or the ML input adapters.
    import boto3
    from botocore.config import Config
    from mlops.replay_clock import ReplaySchedule
    from reco.replay_redis import clock_client

    schedule = ReplaySchedule.from_env(os.environ)
    with clock_client(os.environ["REPLAY_REDIS_CLOCK_URL"]) as client:
        # Let the boundary's retry budget govern the quality report read as well.
        config = Config(retries={"total_max_attempts": 1}) if daily else None
        yield client, schedule, boto3.client("s3", config=config)


def catalog_mounts(root, writer):
    """Keep the export read-only. Only the producer may publish beneath _ml."""
    path = PurePosixPath(root)
    shared = PurePosixPath("/opt/airflow/shared")
    if (shared / "retraining" not in path.parents or ".." in path.parts or str(path) != root
            or "_ml" in path.parts):
        raise ValueError("Expected a dedicated replay export directory under shared/retraining")
    mounts = [k8s.V1VolumeMount(name="shared", mount_path=root, sub_path=str(path.relative_to(shared)),
                                read_only=True)]
    if writer:
        writable = path / "_ml"
        mounts.append(k8s.V1VolumeMount(name="shared", mount_path=str(writable),
                                        sub_path=str(writable.relative_to(shared)), read_only=False))
    return mounts


def worker(*, daily=False, writer=False):
    volumes, mounts = [], []
    root = os.environ.get("ML_REPLAY_CATALOG_ROOT")
    if root:
        mounts.extend(catalog_mounts(root, writer))
    if daily:
        for name, secret in (("replay-ssh", "airflow-replay-ssh"), ("backup-discord", "airflow-backup-discord")):
            volumes.append(k8s.V1Volume(name=name, secret=k8s.V1SecretVolumeSource(secret_name=secret)))
            mounts.append(k8s.V1VolumeMount(name=name, mount_path="/run/" + name, read_only=True))
    base = k8s.V1Container(name="base", volume_mounts=mounts, env=[
        k8s.V1EnvVar(name="REPLAY_REDIS_CLOCK_URL", value_from=k8s.V1EnvVarSource(
            secret_key_ref=k8s.V1SecretKeySelector(name="frontend-env", key="REDIS_URL")))
    ])
    if root:
        # Pin all three pods to the directory used to build these mounts.
        base.env.append(k8s.V1EnvVar(name="ML_REPLAY_CATALOG_ROOT", value=root))
    if daily:
        base.resources = k8s.V1ResourceRequirements(requests={"cpu": "150m", "memory": "512Mi"})
    config = {"pod_override": k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base], volumes=volumes))}
    if daily:
        config["pod_template_file"] = "/opt/airflow/executor/daily-task.yaml"
    return config


def check_image_release():
    try:
        os.stat("/opt/airflow/shared/.ml-image-release")
    except FileNotFoundError:
        return
    raise AirflowSkipException("ML worker image change in progress")


class TriggerTraining(TriggerDagRunOperator):
    def execute(self, context):
        check_image_release()
        from mlops.replay_training import next_training

        ti = context["ti"]
        with replay_services() as (client, schedule, s3):
            if os.environ.get("ML_REPLAY_CATALOG_ROOT"):
                ticket = ti.xcom_pull(task_ids="refresh_materials")
                spec = next_training(client, schedule, ti, s3, ticket=ticket)
            else:
                spec = next_training(client, schedule, ti, s3)
        if spec is None:
            raise AirflowSkipException("No eligible replay cutoff")
        self.trigger_run_id = spec["run_id"]
        self.conf = spec
        return super().execute(context)


with DAG(
    dag_id="replay_automation", schedule="* * * * *", catchup=False,
    max_active_runs=1, is_paused_upon_creation=True,
    start_date=datetime(2019, 11, 1, tzinfo=timezone.utc), tags=["replay"],
) as dag:
    # poll_daily owns the 45s retry budget. Airflow must not retry quality failures.
    @task.branch(executor_config=worker(daily=True), execution_timeout=timedelta(minutes=65), retries=0)
    def close_day():
        from mlops.replay_daily import DailyBlocked, poll_daily
        from mlops.replay_clock import due_now

        context = get_current_context()
        with replay_services(daily=True) as (client, schedule, s3):
            try:
                result = poll_daily(client, schedule, s3, context["run_id"], context["ti"].try_number)
            except DailyBlocked as exc:
                raise AirflowSkipException(str(exc)) from exc
            if result:
                context["ti"].xcom_push(key="day_close", value=result)
            if not due_now(client, schedule, context["ti"]):
                return None
            return "refresh_materials" if os.environ.get("ML_REPLAY_CATALOG_ROOT") else "trigger_training"

    daily = close_day()
    trigger = TriggerTraining(
        task_id="trigger_training", trigger_dag_id="common_model_retraining",
        reset_dag_run=False, skip_when_already_exists=True, wait_for_completion=False,
        fail_when_dag_is_paused=True,
        openlineage_inject_parent_info=False, executor_config=worker(),
    )
    daily >> trigger
    if os.environ.get("ML_REPLAY_CATALOG_ROOT"):
        @task(executor_config=worker(writer=True), retries=0)
        def refresh_materials():
            check_image_release()
            from mlops.replay_training import refresh_materials as publish

            with replay_services() as (client, schedule, s3):
                ticket = publish(client, schedule, get_current_context()["ti"], s3)
            if ticket is None:
                raise AirflowSkipException("Replay catalog not ready")
            return ticket

        daily >> refresh_materials() >> trigger
