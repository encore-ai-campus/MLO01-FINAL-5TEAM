"""Scheduler integration with persisted Soda audits, synthetic ML inputs and the real publisher."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

from ml.retraining.tests.test_steps import purchase_report, recommendation_report, request, selection


class CheckWorker:
    def training_input(self, context):
        return {**selection(context), "snapshot_id": context["snapshot_id"],
                "last_label_confirmed_at_utc": "2019-11-14T17:59:00Z"}

    def build_relations(self, context, selected):
        return "test-rel"

    def train(self, context, selected, retriever):
        return ("rec" if context["model"] == "rec_model" else "conversion") + ("-2026.12.01-5" if context["run_id"] == "qa-good-again" else "-2026.12.01-4")

    def compare(self, context, candidate):
        if context["model"] == "rec_model":
            report = recommendation_report()
        else:
            report = purchase_report()
            report["decision"]["model_versions"] = {"current": context["current_version"], "candidate": candidate}
        return {**report, "run_id": context["run_id"], "current_version": context["current_version"],
                "candidate_version": candidate}

    def register_candidate(self, context, candidate):
        from mlops.checks.verify_model_versions import register
        from mlops.model_versions import configured_publisher
        from ml.trial_registry import digest
        p = configured_publisher(context["model"])
        experiment = p.registry.get_experiment_by_name("two-model-transition")
        relation = dict(retriever_version="test-rel", relation_rows=1, relation_csv_sha256=digest(b"1,2,0.5,1\n"),
                        data_cutoff_at="2019-11-01T00:00:00Z", train_cutoff_at="2019-10-31T23:59:00Z")
        with TemporaryDirectory() as folder:
            _, written = register(p, experiment.experiment_id, Path(folder), int(candidate.rsplit("-", 1)[1]), "online-v2", relation, context["run_id"])
        assert written == candidate

    def serving_validation_passed(self, context, candidate):
        from mlops.model_versions import configured_publisher
        p = configured_publisher(context["model"])
        pointer = p.verified_candidate(context["run_id"])
        p.check_bundle(pointer)
        if context["run_id"] in {"qa-good", "qa-good-again"} and context["model"] == "conversion_model":
            # Only this isolated task process: discard the response of its actual S3 PUT.
            from botocore.client import BaseClient
            original = BaseClient._make_api_call

            def drop_committed_response(client, operation, params):
                result = original(client, operation, params)
                if operation == "PutObject" and params.get("Key") == p.key:
                    BaseClient._make_api_call = original
                    raise ConnectionError("Injected response loss after committed pointer PUT")
                return result

            BaseClient._make_api_call = drop_committed_response
        return pointer[p.version_field] == candidate

    def live_feature_version(self, context):
        return "online-v2"


def start():
    import yaml
    docs = yaml.safe_load_all(Path("mlops/deploy/airflow/template.yaml").read_text(encoding="utf8"))
    dags = Path(os.environ["AIRFLOW__CORE__DAGS_FOLDER"])
    dags.mkdir(exist_ok=True)
    (dags / "common_model_template.py").write_text(next(docs)["data"]["common_model_template.py"], encoding="utf8")
    db = Path(os.environ["AIRFLOW_HOME"]) / "airflow.db"
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    os.execlp("airflow", "airflow", "standalone")


def verify():
    import boto3
    from ml.conversion_model.models.logistic.bundle_registry import object_bytes
    from mlops.checks.verify_quality_publication import load_fixture_input
    from mlops.quality_publication import load_audit

    dag = "common_model_retraining"
    s3 = boto3.client("s3")
    bucket = os.environ["MODEL_BUCKET"]
    db = sqlite3.connect(Path(os.environ["AIRFLOW_HOME"]) / "airflow.db")
    for case in ("duplicate", "good", "good-again"):
        fixture = load_fixture_input(s3, bucket, case)
        spec = request("rec_model")
        spec.pop("model")
        spec.pop("current_version")
        spec.update(fixture)
        spec["models"] = {
            "conversion_model": {
                "current_version": "conversion-2026.12.01-3",
                "evaluation_period_utc": purchase_report()["period_utc"],
            },
            "rec_model": {"current_version": "rec-2026.12.01-3"},
        }
        if case == "good":
            spec.update(cutoff_utc="2019-11-14T18:00:00Z", previous_cutoff_utc="2019-11-14T12:00:00Z")
        if case == "good-again":
            spec["models"]["conversion_model"]["current_version"] = "conversion-2026.12.01-4"
        run_id = spec["run_id"]
        audit = load_audit(s3, bucket, spec)
        assert audit["delta_versions"] == spec["delta_versions"]
        exists = db.execute("SELECT conf FROM dag_run WHERE dag_id=? AND run_id=?", (dag, run_id)).fetchone()
        if not exists:
            subprocess.run(["airflow", "dags", "trigger", dag, "--run-id", run_id, "--conf", json.dumps(spec)], check=True)
        else:
            assert json.loads(exists[0]) == spec, f"Stored DAG request differs for {run_id}"
        for _ in range(150):
            state = db.execute("SELECT state FROM dag_run WHERE dag_id=? AND run_id=?", (dag, run_id)).fetchone()
            if state and state[0] in ("failed", "success"):
                break
            time.sleep(2)
        else:
            raise TimeoutError(f"{dag} run {run_id} did not finish within 300 seconds (state={state})")
        tasks = dict(db.execute("SELECT task_id,state FROM task_instance WHERE dag_id=? AND run_id=? ORDER BY try_number", (dag, run_id)))
        print("AIRFLOW", run_id, state, tasks, flush=True)
        print("AUDIT INPUT", json.dumps(fixture, sort_keys=True), "cutoff", spec["cutoff_utc"], flush=True)
        assert tasks["quality"] == "success"
        for model in spec["models"]:
            assert tasks[model + ".gate"] == ("failed" if case == "duplicate" else "success")
            assert tasks[model + ".train"] == ("upstream_failed" if case == "duplicate" else "success")
            if case == "duplicate":
                assert all(v == "upstream_failed" for k, v in tasks.items() if k.startswith(model + ".") and not k.endswith(".gate"))
        assert state[0] == ("failed" if case == "duplicate" else "success")
        if case != "duplicate":
            from mlops.checks.verify_model_versions import observe
            from mlops.model_versions import configured_publisher
            p = configured_publisher("conversion_model")
            expected = "conversion-2026.12.01-" + ("4" if case == "good" else "5")
            # On a repeated check, the later run or its rollback may already be active.
            receipt_key = f"{p.root}/operations/{run_id}/promote/completed.json"
            receipt = json.loads(object_bytes(p.s3, p.bucket, receipt_key)[0])
            previous = spec["models"]["conversion_model"]["current_version"]
            assert (receipt["run_id"], receipt["expected"], receipt["target_version"]) == (run_id, previous, expected)
            assert tasks["conversion_model.apply"] == "success"
            print("PURCHASE PROMOTION", run_id, previous, "->", expected, flush=True)
            if not exists or p.current()[p.version_field] == expected:
                observe(p, run_id, expected)
            assert not p.registry.get_registered_model(p.registered).aliases.get("candidate")
            attempts, = db.execute("SELECT max(try_number) FROM task_instance WHERE dag_id=? AND run_id=? AND task_id='conversion_model.apply'", (dag, run_id)).fetchone()
            print("apply attempts", run_id, attempts, flush=True)
            assert attempts == 2
    from mlops.checks.verify_model_versions import observe
    from mlops.model_versions import configured_publisher
    from mlops.retraining_dag import PublishingWorker
    publisher = configured_publisher("conversion_model")
    worker = PublishingWorker(CheckWorker())
    old = "conversion-2026.12.01-4"
    new = "conversion-2026.12.01-5"
    context = {"model": "conversion_model", "run_id": "qa-good-again", "current_version": old}
    if publisher.current()[publisher.version_field] == new:
        observe(publisher, "Airflow apply", new)
        assert worker.serving_version_is_healthy(context, new)
    worker.rollback(context, new, old)
    observe(publisher, "Airflow worker rollback", old)
    assert worker.switch(context, new) == old
    assert not worker.serving_version_is_healthy(context, new)
    worker.rollback(context, new, old)
    observe(publisher, "retry after worker rollback", old)


if __name__ == "__main__":
    (start if sys.argv[1:] == ["start"] else verify)()
