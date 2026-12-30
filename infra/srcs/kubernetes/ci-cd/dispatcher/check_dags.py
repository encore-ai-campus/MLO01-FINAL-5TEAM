"""Check the mounted DAGs in the built image, without credentials or a scheduler."""
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch


def check_release_gate(training, trigger, intake):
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
        try:
            intake.execute({})
        except AirflowRescheduleException:
            pass
        else:
            raise ValueError("Performance request must wait during image change")


def check_replay_routing(dag):
    daily = dag.get_task("close_day")
    trigger = dag.get_task("trigger_training")
    if daily.executor_config.get("pod_template_file") != "/opt/airflow/executor/daily-task.yaml":
        raise ValueError("Daily task must use its own worker template")
    if trigger.executor_config.get("pod_template_file") or trigger.trigger_dag_id != "common_model_retraining":
        raise ValueError("ML cutoff preparation must keep the training worker")
    for task in (daily, trigger):
        if task.executor_config["pod_override"].spec.containers[0].image:
            raise ValueError("DAG override must not replace the selected worker image")
    return daily


def check_daily_worker():
    from contextlib import nullcontext
    from datetime import datetime, timezone
    from importlib.util import find_spec
    from shutil import which
    from unittest.mock import Mock
    from mlops import replay_daily

    if not which("ssh") or find_spec("mlops.replay_training") or find_spec("ml.retraining.cutoff_inputs"):
        raise ValueError("Daily worker requires SSH and must not include training code")
    dag = runpy.run_path("/opt/team-dags/replay_automation.py")["dag"]
    task = check_replay_routing(dag)
    cutoff = "2019-11-01T06:00:00Z"
    clock = dict(status="replaying", replay_run_id="test", replay_time_utc=cutoff,
                 updated_at_utc=datetime.now(timezone.utc).isoformat())
    client = Mock()
    client.hgetall.side_effect = lambda key: clock if key == "rec:clock:current" else {}
    client.exists.return_value = 1
    ti = Mock(try_number=1)
    settings = dict(REPLAY_RUN_ID="test", REPLAY_FIRST_CUTOFF_UTC=cutoff, REPLAY_INTERVAL_HOURS="6",
                    REPLAY_REDIS_CLOCK_URL="redis://unused.invalid")
    def context():
        return {"ti": ti, "run_id": "offline"}
    with patch.dict(os.environ, settings), patch.dict(task.python_callable.__globals__, get_current_context=context), \
            patch("reco.replay_redis.clock_client", return_value=nullcontext(client)), patch("boto3.client"), \
            patch.object(replay_daily, "_ssh", side_effect=AssertionError("unexpected SSH")), \
            patch.object(replay_daily, "notify_failure", side_effect=AssertionError("unexpected webhook")):
        for active, expected in ((1, None), (0, "trigger_training")):
            ti.get_dr_count.return_value = active
            if task.python_callable() != expected:
                raise ValueError("Wrong training decision at the cutoff")
    print("Daily worker: isolated template and replay cutoff checks passed")


def read_dags():
    from airflow.sdk import DAG

    dags = {}
    for path in sorted(Path("/opt/team-dags").glob("*.py")):
        for dag in runpy.run_path(str(path)).values():
            if not isinstance(dag, DAG):
                continue
            if dag.dag_id in dags:
                raise ValueError(f"Duplicate DAG {dag.dag_id}")
            dags[dag.dag_id] = dag
    return dags


def load_dags():
    dags = read_dags()
    training = dags["common_model_retraining"]
    for model in ("rec_model", "conversion_model"):
        for stage in ("gate", "prepare", "train", "compare", "register", "apply"):
            training.get_task(f"{model}.{stage}")
    training.get_task("rec_model.relations")
    check_replay_routing(dags["replay_automation"])
    trigger = dags["replay_automation"].get_task("trigger_training")
    if trigger.trigger_dag_id != training.dag_id or "close_day" not in trigger.upstream_task_ids:
        raise ValueError("Replay must trigger the common training DAG after day close")
    expected = {"common_model_retraining", "performance_decline_retraining",
                "replay_automation", "rustfs_d_backup_daily"}
    if set(dags) != expected:
        raise ValueError("Unexpected managed DAG set")
    intake, _ = check_performance_intake(training, dags["performance_decline_retraining"])
    check_release_gate(training, trigger, intake)
    dags["rustfs_d_backup_daily"].get_task("backup_and_verify")
    if "ml.retraining.recommendation_worker" in sys.modules:
        raise ValueError("Parsing DAGs must not import the training worker")
    for name, dag in sorted(dags.items()):
        print(name, len(dag.tasks), "tasks")
    return training, dags["performance_decline_retraining"]



def check_performance_intake(training, intake):
    from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator

    task = intake.get_task("forward_validated_request")
    if (not intake.is_paused_upon_creation or intake.max_active_runs != 1
            or task.trigger_dag_id != training.dag_id
            or not task.skip_when_already_exists or task.reset_dag_run or not task.fail_when_dag_is_paused
            or task.executor_config.get("pod_template_file")):
        raise ValueError("Performance intake must be paused and forward deduplicated runs through the ML worker")
    return task, TriggerDagRunOperator


def check_performance_worker(training, intake):
    from types import SimpleNamespace
    from airflow.sdk.exceptions import AirflowSkipException

    task, operator = check_performance_intake(training, intake)
    quality = training.get_task("quality").python_callable
    spec = {"trigger": "performance_decline", "input_mode": "cutoff_manifests",
            "run_id": "performance-smoke", "replay_run_id": "offline-replay", "snapshot_id": "snapshot",
            "models": {"rec_model": {}, "conversion_model": {}}}
    audit = {"run_id": spec["run_id"], "snapshot_id": spec["snapshot_id"], "status": "pass",
             "downstream_allowed": True, "evaluated_checks": 1, "passed_checks": 1, "failed_checks": 0}
    context = {"dag_run": SimpleNamespace(conf=spec, run_id=spec["run_id"])}
    with patch.dict(os.environ, MODEL_BUCKET="offline"), patch("boto3.client"), \
            patch("ml.retraining.quality_inputs.load_quality_audit", return_value=audit), \
            patch("ml.retraining.cutoff_inputs.checked_pair") as pair:
        quality(spec)
        pair.assert_called_once()
        if pair.call_args.kwargs["audit"] != audit or "T-DRIFT-01" not in pair.call_args.kwargs["targets"]:
            raise ValueError("Common quality task did not verify the actual audit with the worker policy")
    stat = os.stat

    def no_release(path, *args, **kwargs):
        if path == "/opt/airflow/shared/.ml-image-release":
            raise FileNotFoundError(path)
        return stat(path, *args, **kwargs)

    with patch.object(os, "stat", side_effect=no_release), \
            patch("ml.retraining.performance_start.performance_gate") as decision, \
            patch.dict(quality.__globals__, checked_quality=lambda _: None), \
            patch.object(operator, "execute", return_value="forwarded") as dispatch:
        for reason in ("within_range", "await_next_window"):
            decision.return_value = {"trigger": False, "reason": reason}
            try:
                task.execute(context)
            except AirflowSkipException:
                pass
            else:
                raise ValueError("A negative performance decision was accepted")
        dispatch.assert_not_called()
        decision.return_value = {"trigger": True}
        if task.execute(context) != "forwarded" or task.trigger_run_id != spec["run_id"] or task.conf != spec:
            raise ValueError("Validated performance request did not preserve the ML identity")
        dispatch.assert_called_once()


def check_export_tasks(dags):
    for collect, split in ((False, False), (True, False), (True, True)):
        with patch.dict(os.environ):
            os.environ.pop("TRAINING_SOURCE", None)
            if split:
                os.environ["TRAINING_SOURCE"] = "/opt/airflow/shared/retraining/input/nov-full-20261212"
            os.environ.pop("ML_REPLAY_COLLECT_CONFIG", None)
            if collect:
                os.environ["ML_REPLAY_COLLECT_CONFIG"] = "/opt/airflow/shared/retraining/plans/nov-replay.json"
            check_export_mode(dags, collect)


def check_publisher(pod, config):
    pinned = [v.value for v in pod.env if v.name == "ML_EXPECTED_COLLECT_CONFIG"]
    assert pinned == [os.environ.get("ML_REPLAY_COLLECT_CONFIG", "")]
    source = os.environ.get("TRAINING_SOURCE", "")
    env = {v.name: v.value for v in pod.env}
    assert env["ML_EXPECTED_TRAINING_SOURCE"] == source
    assert env.get("TRAINING_SOURCE", "") == source
    if source:
        assert any(m.mount_path == source and m.read_only and
                   m.sub_path == "retraining/input/nov-full-20261212" for m in pod.volume_mounts)
    assert not config.get("pod_template_file") and not pod.image
    assert any(m.sub_path == "retraining" and m.read_only for m in pod.volume_mounts)


def check_export_mode(dags, collect):
    from mlops.replay_export import publish_month

    if not callable(publish_month):
        raise ValueError("ML image must include the monthly exporter")
    run = "nov-replay"
    root = "/opt/airflow/shared/retraining/exports/" + run
    with patch.dict(os.environ, ML_REPLAY_CATALOG_ROOT=root, REPLAY_RUN_ID=run,
                    ML_REPLAY_AUTO_EXPORT="1", ML_REQUIRE_CUTOFF_MANIFESTS="1"):
        module = runpy.run_path(str(dags / "replay_automation.py"))
        graph = module["dag"]
        assert graph.get_task("export_retraining").upstream_task_ids == {"close_day"}
        assert graph.get_task("refresh_materials").upstream_task_ids == {"export_retraining"}
        assert "refresh_materials" in graph.get_task("trigger_training").upstream_task_ids
        expected = {"export_retraining": {"retraining/prepared/" + run, "retraining/exports/" + run},
                    "refresh_materials": {"retraining/exports/" + run + "/_ml"}}
        if collect:
            expected["export_retraining"].add("retraining/input/" + run)
        for task_id in ("close_day", "export_retraining", "refresh_materials", "trigger_training"):
            config = graph.get_task(task_id).executor_config
            pod = config["pod_override"].spec.containers[0]
            writable = {m.sub_path for m in pod.volume_mounts if m.name == "shared" and not m.read_only}
            assert writable == expected.get(task_id, set()), task_id
            if task_id == "export_retraining":
                check_publisher(pod, config)
            if task_id == "close_day":
                assert any(v.name == "ML_REQUIRE_CUTOFF_MANIFESTS" and v.value == "1" for v in pod.env)


def check_worker(training):
    import pyarrow, sklearn, deltalake
    from data06.collect_retraining import collect
    from data06.split_retraining import plan_training
    if not callable(plan_training) or not callable(collect) or deltalake.__version__ != "1.7.0":
        raise ValueError("Missing monthly collector or Delta reader")
    from ml.retraining import conversion_worker, recommendation_worker
    from mlops import replay_clock, replay_training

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
    if role not in {"airflow", "airflow-task", "ml"}:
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
    if role == "airflow-task":
        return check_daily_worker()
    training, intake = load_dags()
    if control:
        from airflow.providers.cncf.kubernetes.executors.kubernetes_executor import KubernetesExecutor

        for model in ("rec_model", "conversion_model"):
            if (Path("/opt/mlo/ml") / model).exists():
                raise ValueError(f"Control image includes training code for {model}")
            for stage in ("register", "apply"):
                if "pod_override" not in training.get_task(f"{model}.{stage}").executor_config:
                    raise ValueError(f"Missing Kubernetes override for {model}.{stage}")
    else:
        check_export_tasks(Path("/opt/team-dags"))
        check_worker(training)
        check_performance_worker(training, intake)


if __name__ == "__main__":
    main(sys.argv[1])
