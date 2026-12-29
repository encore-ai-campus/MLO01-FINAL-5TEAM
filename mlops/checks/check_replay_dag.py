"""Run the packaged DAG against disposable Airflow 3.4 metadata. No scheduler or real services."""
import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
from runpy import run_path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml


def package_dags(dags):
    """Render locally and reproduce the symlinks Kubernetes creates for a ConfigMap volume."""
    config = Path(__file__).resolve().parents[2] / "infra/srcs/kubernetes/airflow"
    resources = list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(config)])))
    maps = {r["metadata"]["name"]: r["data"] for r in resources if r["kind"] == "ConfigMap"}
    release = maps["airflow-worker-release"]
    commit = release["gitCommit"]
    dockerfile = (config / "Dockerfile.control").read_text(encoding="utf8").splitlines()
    assert "FROM airflow_runtime" in dockerfile
    assert not any("ml-train-sha-" in line or "--from=training" in line for line in dockerfile)
    repo = re.escape("seonghyeonjo2/final-project")
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert re.fullmatch(rf"{repo}:ml-train-sha-{commit}@sha256:[0-9a-f]{{64}}", release["image"])
    deployment = next(r for r in resources if r["kind"] == "Deployment" and r["metadata"]["name"] == "airflow")
    spec = deployment["spec"]["template"]["spec"]
    images = {c["image"] for c in spec["initContainers"] + spec["containers"]}
    # The controller and trainer can ship from different commits.
    assert len(images) == 1
    assert re.fullmatch(rf"{repo}:airflow-control-sha-[0-9a-f]{{7}}@sha256:[0-9a-f]{{64}}", next(iter(images)))
    worker = yaml.safe_load(maps["airflow-executor"]["pod_template_file.yaml"])["spec"]["containers"][0]
    env = {v["name"]: v["value"] for v in worker["env"]}
    assert worker["image"] == release["image"]
    assert [e["secretRef"]["name"] for e in worker["envFrom"] if "secretRef" in e] == ["airflow-model-access"]
    assert env["ML_TRAINING_GIT_COMMIT"] == release["gitCommit"] == maps["airflow-config"]["ML_TRAINING_GIT_COMMIT"]
    assert maps["airflow-control-config"]["AIRFLOW__CORE__PARALLELISM"] == "2"
    assert maps["airflow-control-config"]["AIRFLOW__CORE__EXECUTOR"] == "KubernetesExecutor"
    version = dags / "..2026_12_16_00_00_00.000000000"
    version.mkdir(parents=True)
    (dags / "..data").symlink_to(version.name, target_is_directory=True)
    for name, content in maps["airflow-dag"].items():
        (version / name).write_text(content, encoding="utf8")
        (dags / name).symlink_to(Path("..data") / name)


def check_training_pods(dags):
    """Parse the actual ConfigMap in both roles without creating Kubernetes pods."""
    from kubernetes.client import ApiClient

    auth = {f"{model}.{step}" for model in ("rec_model", "conversion_model") for step in ("register", "apply")}
    delays = {
        "rec_model.relations": 45,
        "rec_model.register": 45,
        "conversion_model.register": 45,
        "rec_model.apply": 10,
        "conversion_model.apply": 10,
    }
    for executor in ("LocalExecutor", "KubernetesExecutor"):
        with patch.dict(os.environ, AIRFLOW__CORE__EXECUTOR=executor):
            dag = run_path(str(dags / "common_model_retraining.py"))["common_model_retraining"]
        assert {t.task_id for t in dag.tasks if t.retries} == set(delays)
        for task_id, delay in delays.items():
            task = dag.get_task(task_id)
            assert (task.retries, task.retry_delay.total_seconds()) == (2, delay), task_id
        overrides = {t.task_id: t.executor_config["pod_override"]
                     for t in dag.tasks if "pod_override" in t.executor_config}
        assert set(overrides) == (auth if executor == "KubernetesExecutor" else set())
        with ApiClient() as api:
            for task_id, pod in overrides.items():
                env = [{"name": key, "valueFrom": {"secretKeyRef": {"name": "mlflow-env", "key": key}}}
                       for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")]
                assert api.sanitize_for_serialization(pod) == {
                    "spec": {"containers": [{"name": "base", "env": env}]}
                }, task_id
        print("training", executor, "credential overrides", sorted(overrides), "retry seconds", delays)


def check_catalog_tasks(dags):
    """Check both the opt-in graph and PVC permissions without starting a worker."""
    root = "/opt/airflow/shared/retraining/export"
    with patch.dict(os.environ, ML_REPLAY_CATALOG_ROOT=root):
        graph = run_path(str(dags / "replay_automation.py"))["dag"]
    assert graph.get_task("refresh_materials").upstream_task_ids == {"close_day"}
    trigger = graph.get_task("trigger_training")
    assert "refresh_materials" in trigger.upstream_task_ids and trigger.trigger_rule == "all_success"
    for task_id in ("close_day", "refresh_materials", "trigger_training"):
        config = graph.get_task(task_id).executor_config
        pod = config["pod_override"].spec.containers[0]
        mounts = {v.mount_path: (v.sub_path, v.read_only) for v in pod.volume_mounts if v.name == "shared"}
        expected = {root: ("retraining/export", True)}
        if task_id == "refresh_materials":
            assert not config.get("pod_template_file") and not pod.image
            expected[root + "/_ml"] = ("retraining/export/_ml", False)
        assert mounts == expected, task_id
        assert any(v.name == "ML_REPLAY_CATALOG_ROOT" and v.value == root for v in pod.env)


def check_daily(dag):
    """Use real Airflow task state and the producer's resume protocol, with local service doubles."""
    from airflow.models.xcom import build_xcom_read_query, select_producers
    from airflow.utils.session import create_session

    from mlops.checks.test_replay_daily import DayTests

    for recover in (True, False):
        fixture = DayTests()
        try:
            fixture.setUp()
            fixture.client.delete(f"rec:day-close:{fixture.run}:manifest")
            sleep = fixture.resume_on_sleep()
            failed = fixture.failed(transient=recover, stages={"quality": "success" if recover else "exit-1"})
            replies = iter([dict(failed, status="waiting", stages={}), failed, dict(fixture.ssh.return_value, attempt=2)])

            def reconcile(request):
                assert not fixture.client.exists(fixture.signal_key)
                response = next(replies)
                assert request["attempt"] == response["attempt"]
                if response["status"] == "complete":
                    assert request["pin"] == fixture.pin
                    fixture.publish(attempt=2)
                return response

            fixture.ssh.side_effect = reconcile
            with patch("reco.replay_redis.clock_client", return_value=nullcontext(fixture.client)), \
                    patch("boto3.client", return_value=fixture.s3):
                for expected in (("success",) if recover else ("failed", "skipped")):
                    run = dag.test()
                    states = {t.task_id: t.state for t in run.get_task_instances()}
                    downstream = "upstream_failed" if expected == "failed" else "skipped"
                    assert states == {"close_day": expected, "trigger_training": downstream}, states
                    print("daily", run.run_id, fixture.day, states)
                if recover:
                    assert [c.args[0] for c in sleep.call_args_list] == [20, 45, 1]
                    assert fixture.client.hlen(fixture.signal_key) == 1
                    producers = select_producers(dag_ids=dag.dag_id, run_id=run.run_id, task_ids="close_day")
                    with create_session() as session:
                        query = build_xcom_read_query(producer_ids=producers, key="day_close")
                        receipt = session.scalars(query).one().value
                        assert receipt["attempt"] == 2 and receipt["delta_version"] == 0 and receipt["retries"] == 1
                    fixture.notify.assert_not_called()
                else:
                    assert fixture.ssh.call_count == 2 and not fixture.client.exists(fixture.signal_key)
                    fixture.notify.assert_called_once()
        finally:
            fixture.doCleanups()


def check_dag_registration(conn):
    errors = conn.execute("select filename,stacktrace from import_error").fetchall()
    assert not errors, errors
    rows = conn.execute("select dag_id, is_paused from dag").fetchall()
    expected = {"common_model_retraining", "performance_decline_retraining",
                "replay_automation", "rustfs_d_backup_daily"}
    assert len(rows) == len(expected) and set(dict(rows)) == expected, rows
    assert dict(rows)["performance_decline_retraining"] == 1, "Performance intake must start paused"
    print("DAGs", sorted(expected))


def check(home):
    dags = home / "dags"
    package_dags(dags)
    db = home / "airflow.db"
    # A new, local SQLite database only. Never start the scheduler or the training workers.
    os.environ.update(
        AIRFLOW_HOME=str(home), AIRFLOW__CORE__LOAD_EXAMPLES="false", AIRFLOW__CORE__EXECUTOR="LocalExecutor",
        AIRFLOW__CORE__DAGS_FOLDER=str(dags), AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=f"sqlite:///{db}",
        MLO_TRAINING_WORKER="ml.retraining.recommendation_worker:create_worker",
        ML_CONVERSION_WORKER_FACTORY="ml.retraining.conversion_worker:create_worker",
        ML_RECOMMENDATION_INPUT_FACTORY="ml.retraining.service_validation:create_recommendation_inputs",
        ML_REQUIRE_CUTOFF_MANIFESTS="1", ML_RETRAINING_OUTPUT_ROOT=str(home / "out"),
        AWS_EC2_METADATA_DISABLED="true", MODEL_BUCKET="fixture", REPLAY_RUN_ID="october-synthetic",
        REPLAY_FIRST_CUTOFF_UTC="2019-10-27T00:00:00Z", REPLAY_INTERVAL_HOURS="6",
        REPLAY_REDIS_CLOCK_URL="redis://127.0.0.1:1/0",
    )
    for command in (["db", "migrate"], ["dags", "reserialize"]):
        subprocess.run([sys.executable, "-m", "airflow", *command], check=True)
    sys.path.insert(0, str(dags))
    from airflow import settings
    from ml.retraining.tests.test_cutoff_inputs import CutoffInputsTests
    from mlops.checks.test_replay_automation import stage_inputs
    from replay_automation import dag

    inputs = CutoffInputsTests()
    import fakeredis
    client = fakeredis.FakeRedis(decode_responses=True)
    client.set("rec:clock:writer", "test", ex=300)
    conn = sqlite3.connect(db)
    try:
        check_dag_registration(conn)
        check_catalog_tasks(dags)
        check_training_pods(dags)
        inputs.setUp()
        conn.execute("update dag set is_paused=0 where dag_id='common_model_retraining'")
        conn.commit()
        for day in (27, 28):
            request, folder, s3 = stage_inputs(inputs, day)
            client.hset("rec:clock:current", mapping={
                "replay_run_id": request["replay_run_id"], "status": "replaying",
                "replay_time_utc": request["cutoff_utc"], "updated_at_utc": datetime.now(timezone.utc).isoformat()})
            with patch("reco.replay_redis.clock_client", return_value=nullcontext(client)), \
                    patch("boto3.client", return_value=s3), \
                    patch("mlops.replay_daily._ssh", side_effect=AssertionError("Unexpected SSH")), \
                    patch("mlops.replay_daily.notify_failure", side_effect=AssertionError("Unexpected webhook")):
                for expected in ("success", "skipped"):
                    run = dag.test()
                    states = {t.task_id: t.state for t in run.get_task_instances()}
                    assert states == {"close_day": "success", "trigger_training": expected}, states
                    print(run.run_id, request["run_id"], request["cutoff_utc"], states)
            rows = conn.execute("select run_id,state,conf from dag_run where dag_id='common_model_retraining' "
                                "and state='queued'").fetchall()
            assert len(rows) == 1 and rows[0][0] == request["run_id"], "Expected exactly one new run"
            assert json.loads(rows[0][2]) == json.loads((folder / "inputs/request.json").read_bytes())
            # Simulate completion of the first training run so the next cutoff can proceed.
            if day == 27:
                conn.execute("update dag_run set state='success' where dag_id='common_model_retraining' "
                             "and run_id=?", (request["run_id"],))
                conn.commit()
        check_daily(dag)
    finally:
        inputs.doCleanups()
        conn.close()
        client.close()
        asyncio.run(settings.dispose_async_engine())


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(Path(folder))
