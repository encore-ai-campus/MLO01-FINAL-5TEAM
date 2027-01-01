"""Read back the Cloud artifacts passed to Ansible, using fixture identities only."""

import io
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import yaml
from scripts.render import main
from scripts.web_identity import EXECUTOR_SA, MOUNT, VOLUME
from test_airflow_identity import run_overrides
from test_cloud import FRONTEND, fixture, identity, resource


class RenderedIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binding = identity()
        cls.accounts = binding[0]
        settings = {
            "TF_VAR_account_id": "123456789012",
            "CLOUD_FRONTEND_IMAGE": FRONTEND,
            "CLOUD_LIVE_RUN_ID": "",
            "CLOUD_DAILY_IMAGE": "example.invalid/task@sha256:" + "a" * 64,
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("scripts.render.GENERATED", Path(folder)),
            patch("scripts.render.load_binding", return_value=binding),
            patch.dict(os.environ, settings),
            patch("sys.stdin", io.StringIO(json.dumps(fixture()))),
            patch("sys.stdout", io.StringIO()),
        ):
            main()
            (out,) = Path(folder).glob("cloud-*")
            cls.docs = {
                f.relative_to(out).as_posix(): list(yaml.safe_load_all(f.read_bytes()))
                for f in out.rglob("*.yaml")
            }

    def test_frontend_image(self):
        doc = resource(self.docs["frontend.yaml"], "Deployment", "frontend")
        pod = doc["spec"]["template"]["spec"]
        images = {
            c["name"]: c["image"] for c in pod["initContainers"] + pod["containers"]
        }
        self.assertEqual(images["django"], FRONTEND)
        self.assertEqual(images["copy-static"], FRONTEND)
        self.assertTrue(images["nginx"].startswith("nginx:"))

    def check_container(self, container, role):
        env = {v["name"]: v.get("value") for v in container["env"]}
        self.assertEqual(env["AWS_ROLE_ARN"], self.accounts[role]["role_arn"])
        self.assertEqual(env["AWS_WEB_IDENTITY_TOKEN_FILE"], f"{MOUNT}/token")
        self.assertEqual(env["AWS_EC2_METADATA_DISABLED"], "true")
        self.assertIn(
            {"name": VOLUME, "mountPath": MOUNT, "readOnly": True},
            container["volumeMounts"],
        )

    def check_volume(self, spec):
        (volume,) = [v for v in spec["volumes"] if v["name"] == VOLUME]
        (source,) = volume["projected"]["sources"]
        self.assertEqual(source["serviceAccountToken"]["audience"], "sts.amazonaws.com")

    def check_pod(self, spec, role):
        self.assertEqual(
            spec["serviceAccountName"], self.accounts[role]["service_account"]
        )
        self.check_volume(spec)
        for container in spec.get("initContainers", []) + spec["containers"]:
            self.check_container(container, role)

    def test_db_reference_is_confined_to_one_rendered_training_task(self):
        airflow = deepcopy(self.docs["airflow.yaml"])
        dag = resource(airflow, "ConfigMap", "airflow-dag")
        source = dag["data"].pop("common_model_retraining.py")
        other = yaml.safe_dump(airflow + self.docs["airflow-task.yaml"])
        self.assertNotIn("airflow-model-db", other)
        self.assertNotIn("REC_POSTGRES_DSN", other)
        self.assertNotIn("airflow-model-access", other)
        training, _ = run_overrides(source)
        self.assertIn("rec_model.relations", set(training))
        pod = training["rec_model.relations"].executor_config["pod_override"]
        (dsn,) = pod.spec.containers[0].env
        self.assertEqual(dsn.value_from.secret_key_ref.name, "airflow-model-db")

    def test_accounts_and_separate_csi_patch(self):
        sas = self.docs["service-accounts.yaml"]
        self.assertEqual(len({s["metadata"]["name"] for s in sas}), 12)
        self.assertTrue(all(s["metadata"]["namespace"] == "default" for s in sas))
        self.assertEqual(
            {s["metadata"]["name"] for s in sas if s["automountServiceAccountToken"]},
            {"team5-delta-loader", "team5-spark-decision"},
        )
        (csi,) = self.docs["patches/ebs-csi-controller.patch.yaml"]
        self.assertEqual(
            csi["metadata"], {"namespace": "kube-system", "name": "ebs-csi-controller"}
        )
        pod = csi["spec"]["template"]["spec"]
        self.assertEqual([c["name"] for c in pod["containers"]], ["ebs-plugin"])
        self.check_pod(pod, "ebs-csi-controller")

    def test_deployments(self):
        for file, role in (
            ("backend", "backend-read"),
            ("mlflow", "mlflow-artifact"),
            ("feedback", "feedback-loader"),
        ):
            dep = resource(self.docs[file + ".yaml"], "Deployment", "")
            self.check_pod(dep["spec"]["template"]["spec"], role)

    def test_live_decision_uses_only_kafka(self):
        self.assertNotIn("live-spark-decision.yaml", self.docs)
        self.assertNotIn("live-decision", self.accounts)
        [deployment] = self.docs["live-decision.yaml"]
        self.assertEqual(deployment["metadata"]["name"], "live-decision")
        spec = deployment["spec"]
        self.assertEqual(spec["replicas"], 1)
        self.assertEqual(spec["strategy"], {"type": "Recreate"})
        pod = spec["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("serviceAccountName", pod)
        self.assertNotIn("volumes", pod)
        [worker] = pod["containers"]
        self.assertEqual(
            worker["command"], ["python3", "-u", "/opt/data06/live_decision.py"]
        )
        self.assertNotIn("args", worker)
        self.assertRegex(
            worker["image"],
            r"^seonghyeonjo2/final-project:data06-sha-[a-f0-9]{7,40}@sha256:[0-9a-f]{64}$",
        )
        env = {e["name"]: e["value"] for e in worker["env"]}
        self.assertLess(list(env).index("RUN_ID"), list(env).index("LIVE_STATE_TOPIC"))
        self.assertEqual(
            env,
            {
                "RUN_ID": "run-1",
                "ACTION_TOPIC": "rec_behavior_live",
                "REFINED_TOPIC": "rec_behavior_live_clean",
                "LIVE_STATE_TOPIC": "live-judge-$(RUN_ID)",
                "DATA06_DECISION_ID_RETENTION_SECONDS": "10800",
                "KAFKA_BOOTSTRAP_SERVERS": "192.0.2.9:9092,192.0.2.10:9092,192.0.2.11:9092",
            },
        )

    def test_operator_driver_and_executor_share_only_their_service_role(self):
        for job in self.docs["spark-operator.yaml"]:
            role = job["metadata"]["name"].removesuffix("-operator")
            spec = job["spec"]
            self.assertEqual(spec["driver"]["serviceAccount"], "team5-" + role)
            self.assertEqual(
                spec["sparkConf"][EXECUTOR_SA], "team5-" + role + "-executor"
            )
            self.check_volume(spec)
            for component in ("driver", "executor"):
                self.check_container(spec[component], role)

    def test_nested_jobs_and_probe(self):
        (day,) = self.docs["day-close.yaml"]
        job = yaml.safe_load(day["data"]["job.yaml"])
        self.check_pod(job["spec"]["template"]["spec"], "day-close")
        (task,) = self.docs["airflow-task.yaml"]
        self.check_pod(
            yaml.safe_load(task["data"]["daily-task.yaml"])["spec"], "day-close"
        )
        docs = self.docs["redis-consumer.yaml"]
        cron = resource(docs, "CronJob", "redis-db0-rebuild-template")
        self.check_pod(
            cron["spec"]["jobTemplate"]["spec"]["template"]["spec"], "redis-rebuild"
        )
        self.assertNotIn(
            "AWS_ROLE_ARN",
            yaml.safe_dump(resource(docs, "CronJob", "redis-db0-recovery")),
        )
