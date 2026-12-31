"""Offline #283 rehearsal. No cluster credentials, live storage or scheduler."""
import ast
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mlops.deploy.airflow import trial_283 as trial

RUN = "demo-329"
SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
REPO = "registry.invalid/team"
TASK = REPO + ":airflow-task-sha-" + "d" * 7 + "@" + DIGEST
IMAGE = REPO + ":ml-train-sha-" + SHA + "@" + DIGEST
RELEASE = {"metadata": {"name": "airflow-worker-release"}, "data": {"gitCommit": SHA, "image": IMAGE}}
REPLAY = '''from datetime import datetime, timedelta, timezone
from airflow.sdk import DAG, get_current_context, task
from airflow.sdk.exceptions import AirflowSkipException
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from kubernetes.client import models as k8s

TRIAL_TRAINING_DAG = "common_model_retraining_283_1218"


def replay_services(*, daily=False):
    if current_run != "nov-full-20261212":
        raise ValueError("Wrong replay")
    if endpoint.hostname != "redis.replay-283-1218.svc.cluster.local":
        raise ValueError("Wrong Redis")
    if Bucket != "team5-replay-283-1218":
        raise ValueError("Wrong bucket")
    return schedule.first + timedelta(hours=6, minutes=30)


def worker(*, daily=False):
    env = [k8s.V1EnvVar(name="REPLAY_REDIS_CLOCK_URL", value_from=k8s.V1EnvVarSource(
        secret_key_ref=k8s.V1SecretKeySelector(name="replay-283-1218-redis", key="REDIS_URL"))),
        k8s.V1EnvVar(name="REPLAY_RUN_ID", value="nov-full-20261212")]
    base = k8s.V1Container(name="base", env=env, volume_mounts=[])
    return {"pod_override": k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base]))}


class TrialTrainingTaskInstance:
    def __init__(self, ti):
        self.ti = ti


class TriggerTraining(TriggerDagRunOperator):
    pass


with DAG(dag_id="replay_automation_283_1218"):
    pass
'''


def snapshot():
    mounts = [
        {"name": "shared", "mountPath": trial.SHARED, "readOnly": True},
        {"name": "shared", "mountPath": trial.OUTPUT, "subPath": "retraining/283-1218"},
        {"name": "dags", "mountPath": "/opt/team-dags", "readOnly": True},
    ]
    env = [{"name": "MODEL_BUCKET", "value": "team5-replay-283-1218"},
           {"name": "ML_TRAINING_GIT_COMMIT", "value": "c" * 40}]
    base = {"name": "base", "image": REPO + ":old", "volumeMounts": mounts, "env": env}
    volumes = [{"name": "shared", "persistentVolumeClaim": {"claimName": "airflow-shared"}},
               {"name": "dags", "configMap": {"name": "airflow-dag"}}]
    pod = {"kind": "Pod", "spec": {"containers": [base], "volumes": volumes}}
    return {"metadata": {"name": "airflow-dag", "resourceVersion": "42"}, "data": {
        trial.WORKER: json.dumps(pod), trial.REPLAY: REPLAY,
        trial.TRAINING: 'DAG_ID = "common_model_retraining_283_1218"\nPOD_TEMPLATE = "/opt/team-dags/training-worker-283.yaml"\n',
        "trial-279.py": "unchanged", ".airflowignore": "unchanged", "replay_automation.py": "unchanged"}}


def prepare(source=None, **options):
    settings = dict(run=RUN, speed=10, commit=SHA, digest=DIGEST, daily_image=TASK)
    return trial.prepare(source or snapshot(), RELEASE, trial.Settings(**(settings | options)))


class TrialTest(unittest.TestCase):
    def test_local_plan_does_not_touch_inputs_or_replace_a_previous_plan(self):
        with TemporaryDirectory() as tmp:
            source, release, output = (Path(tmp) / name for name in ("source", "release", "plan"))
            source.write_text(json.dumps(snapshot()), encoding="utf-8")
            release.write_text(json.dumps(RELEASE), encoding="utf-8")
            args = ["trial", str(source), str(release), str(output), "--run", RUN, "--speed", "10",
                    "--commit", SHA, "--digest", DIGEST, "--daily-image", TASK]
            with patch.object(sys, "argv", args):
                trial.main()
                with self.assertRaises(FileExistsError):
                    trial.main()
            result = json.loads(output.read_bytes())
            self.assertEqual(json.loads(source.read_bytes()), snapshot())
            self.assertEqual(result["mergePatch"], prepare())
            storage = result["storage"]
            export = "retraining/exports/" + RUN
            self.assertEqual(storage["directories"][export]["mode"], "2750")
            self.assertEqual(storage["directories"][export + "/relations"], {"owner": "publisher", "mode": "0550"})
            self.assertEqual(storage["directories"][export + "/_ml"]["owner"], "worker")
            self.assertEqual(len(storage["publisherFiles"]), 4)

    def test_reject_duplicate_or_conflicting_sources(self):
        for entry in ({"name": "MODEL_BUCKET"}, {"name": "ML_REPLAY_MATERIALS_SHA256"},
                      {"name": "ML_REPLAY_DATA_PATH", "valueFrom": {}}, {"name": "REPLAY_REDIS_CLOCK_URL"}):
            source = snapshot()
            pod = json.loads(source["data"][trial.WORKER])
            pod["spec"]["containers"][0]["env"].append(entry)
            source["data"][trial.WORKER] = json.dumps(pod)
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                prepare(source)

    def test_trial_paths_select_the_three_real_inventory_locations(self):
        from mlops.replay_training import _catalog_inventory

        pod = json.loads(prepare()["data"][trial.WORKER])
        env = {item["name"]: item["value"] for item in pod["spec"]["containers"][0]["env"]}
        with patch.dict("os.environ", env, clear=True):
            for hour in ("00", "06", "12"):
                files = _catalog_inventory(RUN, f"2019-11-27T{hour}:00:00Z")
                self.assertEqual(files.manifest.parent.name, hour)
                self.assertEqual(files.marker.name, "materials.json.sha256")
            self.assertIsNone(_catalog_inventory(RUN, "2019-11-27T18:00:00Z"))

    def test_only_trial_keys_and_precondition(self):
        original = snapshot()
        before = copy.deepcopy(original)
        plan = prepare(original)
        self.assertEqual(original, before)
        self.assertEqual(set(plan["data"]), {trial.WORKER, trial.REPLAY})
        self.assertEqual(plan["metadata"], original["metadata"])
        dag = plan["data"][trial.REPLAY]
        self.assertIn("redis.replay-283-1218", dag)
        self.assertIn("team5-replay-283-1218", dag)
        self.assertNotIn("nov-full-20261212", dag)
        self.assertIn("2019-12-03T22:00:00", dag)
        self.assertIn("2019-12-05T09:00:00", prepare(speed=15)["data"][trial.REPLAY])

    def test_worker_receipt_and_scoped_input(self):
        pod = json.loads(prepare()["data"][trial.WORKER])
        base = pod["spec"]["containers"][0]
        self.assertEqual(base["image"], IMAGE)
        env = {e["name"]: e["value"] for e in base["env"]}
        self.assertEqual(env["ML_TRAINING_GIT_COMMIT"], SHA)
        self.assertEqual(env["REPLAY_RUN_ID"], RUN)
        root = env["ML_REPLAY_CATALOG_ROOT"]
        self.assertTrue(root.startswith(trial.OUTPUT + "/"))
        self.assertEqual(env["ML_REPLAY_POLICY_PATH"], root + "/policy.json")
        self.assertEqual(env["ML_REPLAY_DATA_PATH"], root + "/data.json")
        self.assertEqual(env["ML_REPLAY_MATERIALS_SHA256_PATH"], root + "/_ml/demo-329/HH/materials.json.sha256")
        mounts = {m["mountPath"]: m for m in base["volumeMounts"]}
        self.assertTrue(mounts[root]["readOnly"])
        self.assertEqual(mounts[root]["subPath"], "retraining/exports/demo-329")
        self.assertTrue(mounts[trial.OUTPUT]["subPath"].endswith("/demo-329"))

    def test_only_inventory_writer_overlays_ml(self):
        code = ast.parse(prepare()["data"][trial.REPLAY])
        fn = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == "trial_worker")
        for writer in (False, True):
            base = Mock(volume_mounts=[])
            redis = Mock()
            redis.name = "REPLAY_REDIS_CLOCK_URL"
            redis.value_from.secret_key_ref.name = "replay-283-1218-redis"
            base.env = [redis]
            pod = Mock()
            pod.spec.containers = [base]
            namespace = dict(worker=lambda **kwargs: {"pod_override": pod}, TEMPLATE_KEYS=[],
                             k8s=Mock(V1VolumeMount=dict), CATALOG="/catalog", EXPORT="exports/run",
                             SHARED_VOLUME="shared")
            exec(compile(ast.Module(body=[fn], type_ignores=[]), "<trial>", "exec"), namespace)
            namespace["trial_worker"](writer=writer)
            expected = dict(name="shared", mount_path="/catalog/_ml", sub_path="exports/run/_ml", read_only=False)
            self.assertEqual(base.volume_mounts, [expected] if writer else [])

    def test_wrong_receipt_or_old_run(self):
        for bad in (dict(commit="c" * 40), dict(digest="sha256:" + "0" * 64), dict(speed=20),
                    dict(run="../other"), dict(run="nov-full-20261212"), dict(daily_image=IMAGE)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prepare(**bad)

    def test_drift_is_blocked(self):
        for key, old in ((trial.TRAINING, "training-worker-283.yaml"), (trial.REPLAY, "TrialTrainingTaskInstance"),
                         (trial.REPLAY, "replay-283-1218-redis"), (trial.WORKER, "airflow-shared"),
                         (trial.WORKER, '"readOnly": true'), (trial.WORKER, "MODEL_BUCKET")):
            source = snapshot()
            source["data"][key] = source["data"][key].replace(old, '"readOnly": false' if "readOnly" in old else "lost")
            with self.subTest(old=old), self.assertRaises(ValueError):
                prepare(source)
