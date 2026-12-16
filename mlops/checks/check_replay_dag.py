"""Run the packaged DAG against disposable Airflow 3.4 metadata. No scheduler or real services."""
import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fakeredis
import yaml


def package_dags(dags):
    """Render locally and reproduce the symlinks Kubernetes creates for a ConfigMap volume."""
    config = Path(__file__).resolve().parents[2] / "infra/srcs/kubernetes/airflow"
    resources = yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(config)]))
    maps = {r["metadata"]["name"]: r["data"] for r in resources if r["kind"] == "ConfigMap"}
    release = maps["airflow-worker-release"]
    worker = yaml.safe_load(maps["airflow-executor"]["pod_template_file.yaml"])["spec"]["containers"][0]
    env = {v["name"]: v["value"] for v in worker["env"]}
    assert worker["image"] == release["image"]
    assert env["ML_TRAINING_GIT_COMMIT"] == release["gitCommit"] == maps["airflow-config"]["ML_TRAINING_GIT_COMMIT"]
    assert maps["airflow-control-config"]["AIRFLOW__CORE__PARALLELISM"] == "2"
    version = dags / "..2026_12_16_00_00_00.000000000"
    version.mkdir(parents=True)
    (dags / "..data").symlink_to(version.name, target_is_directory=True)
    for name, content in maps["airflow-dag"].items():
        (version / name).write_text(content, encoding="utf8")
        (dags / name).symlink_to(Path("..data") / name)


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
    client = fakeredis.FakeRedis(decode_responses=True)
    client.set("rec:clock:writer", "test", ex=300)
    conn = sqlite3.connect(db)
    try:
        errors = conn.execute("select filename,stacktrace from import_error").fetchall()
        assert not errors, errors
        ids = {row[0] for row in conn.execute("select dag_id from dag")}
        assert ids == {"common_model_retraining", "replay_automation", "rustfs_d_backup_daily"}, ids
        print("DAGs", sorted(ids))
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
    finally:
        inputs.doCleanups()
        conn.close()
        client.close()
        asyncio.run(settings.dispose_async_engine())


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(Path(folder))
