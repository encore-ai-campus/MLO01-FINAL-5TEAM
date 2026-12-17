"""Check the mounted DAGs in the built image, without credentials or a scheduler."""
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch


def check_release_gate(training, trigger):
    from airflow.sdk.exceptions import AirflowRescheduleException, AirflowSkipException

    stat = os.stat

    def switching(path, *args, **kwargs):
        if path == "/opt/airflow/shared/.ml-image-release":
            return True
        return stat(path, *args, **kwargs)

    with patch.object(os, "stat", side_effect=switching):
        try:
            training.get_task("request").pre_execute({})
        except AirflowRescheduleException:
            pass
        else:
            raise ValueError("Training request did not defer during image change")
        try:
            trigger.execute({})
        except AirflowSkipException:
            pass
        else:
            raise ValueError("Replay attempted to reserve a new cutoff during image change")


def load_dags():
    from airflow.sdk import DAG

    dags = {}
    for path in sorted(Path("/opt/team-dags").glob("*.py")):
        for dag in runpy.run_path(str(path)).values():
            if isinstance(dag, DAG):
                if dag.dag_id in dags:
                    raise ValueError(f"Duplicate DAG {dag.dag_id}")
                dags[dag.dag_id] = dag

    training = dags["common_model_retraining"]
    for model in ("rec_model", "conversion_model"):
        for stage in ("gate", "prepare", "train", "compare", "register", "apply"):
            training.get_task(f"{model}.{stage}")
    training.get_task("rec_model.relations")
    trigger = dags["replay_automation"].get_task("trigger_training")
    if trigger.trigger_dag_id != training.dag_id or "close_day" not in trigger.upstream_task_ids:
        raise ValueError("Replay must trigger the common training DAG after day close")
    check_release_gate(training, trigger)
    dags["rustfs_d_backup_daily"].get_task("backup_and_verify")
    if "ml.retraining.recommendation_worker" in sys.modules:
        raise ValueError("Parsing DAGs must not import the training worker")
    for name, dag in sorted(dags.items()):
        print(name, len(dag.tasks), "tasks")
    return training


def check_worker(training):
    import pyarrow, sklearn
    from ml.retraining import conversion_worker, recommendation_worker
    from mlops import replay_clock, replay_daily, replay_training

    # Exercise the real deferred factory and task wrapper without training or publishing.
    for model in ("rec_model", "conversion_model"):
        context = {"model": model, "current_version": "previous", "run_id": "image-check"}
        with patch.object(recommendation_worker.ConfiguredWorker, "train",
                          create=True, return_value="candidate") as train:
            result = training.get_task(f"{model}.train").python_callable(context, {}, None)
            train.assert_called_once_with(context, {}, None)
            if result != "candidate":
                raise ValueError(f"Unexpected training result for {model}")


def main(role):
    if role not in {"airflow", "ml"}:
        raise ValueError(role)
    control = role == "airflow"
    os.environ.update(
        AIRFLOW_HOME="/tmp/airflow", AIRFLOW__CORE__LOAD_EXAMPLES="false",
        AIRFLOW__CORE__EXECUTOR="KubernetesExecutor" if control else "LocalExecutor",
        MLO_TRAINING_WORKER="ml.retraining.recommendation_worker:create_worker",
        ML_RECOMMENDATION_INPUT_FACTORY="ml.retraining.service_validation:create_recommendation_inputs",
        ML_CONVERSION_WORKER_FACTORY="ml.retraining.conversion_worker:create_worker",
        # A direct callable check runs without Airflow task metadata or usage records.
        ML_RETRAINING_OUTPUT_ROOT="", AWS_EC2_METADATA_DISABLED="true",
    )
    training = load_dags()
    if control:
        from airflow.providers.cncf.kubernetes.executors.kubernetes_executor import KubernetesExecutor

        for model in ("rec_model", "conversion_model"):
            if (Path("/opt/mlo/ml") / model).exists():
                raise ValueError(f"Control image includes training code for {model}")
            for stage in ("register", "apply"):
                if "pod_override" not in training.get_task(f"{model}.{stage}").executor_config:
                    raise ValueError(f"Missing Kubernetes override for {model}.{stage}")
    else:
        check_worker(training)


if __name__ == "__main__":
    main(sys.argv[1])
