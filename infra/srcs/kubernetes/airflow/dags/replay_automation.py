"""Watch replay time and dispatch the shared training DAG from validated ML inputs."""
from contextlib import contextmanager
import os
from datetime import datetime, timedelta, timezone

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


def worker(*, daily=False):
    volumes, mounts = [], []
    if daily:
        for name, secret in (("replay-ssh", "airflow-replay-ssh"), ("backup-discord", "airflow-backup-discord")):
            volumes.append(k8s.V1Volume(name=name, secret=k8s.V1SecretVolumeSource(secret_name=secret)))
            mounts.append(k8s.V1VolumeMount(name=name, mount_path="/run/" + name, read_only=True))
    base = k8s.V1Container(name="base", volume_mounts=mounts, env=[
        k8s.V1EnvVar(name="REPLAY_REDIS_CLOCK_URL", value_from=k8s.V1EnvVarSource(
            secret_key_ref=k8s.V1SecretKeySelector(name="frontend-env", key="REDIS_URL")))
    ])
    if daily:
        base.resources = k8s.V1ResourceRequirements(requests={"cpu": "150m", "memory": "512Mi"})
    config = {"pod_override": k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base], volumes=volumes))}
    if daily:
        config["pod_template_file"] = "/opt/airflow/executor/daily-task.yaml"
    return config


class TriggerTraining(TriggerDagRunOperator):
    def execute(self, context):
        # Skip before reserving the cutoff. The next replay poll can submit it.
        try:
            os.stat("/opt/airflow/shared/.ml-image-release")
        except FileNotFoundError:
            pass
        else:
            raise AirflowSkipException("ML worker image change in progress")
        from mlops.replay_training import next_training

        with replay_services() as (client, schedule, s3):
            spec = next_training(client, schedule, context["ti"], s3)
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
            return "trigger_training" if due_now(client, schedule, context["ti"]) else None

    close_day() >> TriggerTraining(
        task_id="trigger_training", trigger_dag_id="common_model_retraining",
        reset_dag_run=False, skip_when_already_exists=True, wait_for_completion=False,
        fail_when_dag_is_paused=True,
        openlineage_inject_parent_info=False, executor_config=worker(),
    )
