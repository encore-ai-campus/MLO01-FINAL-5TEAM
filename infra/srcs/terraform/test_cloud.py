"""Offline integration checks. No kubeconfig, credentials or backend required."""

import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import yaml
from scripts.identity_bridge import SERVICES, validate_binding
from scripts.inventory import inventory
from scripts.render import REGION, daily_release, render, resources
from test_identity_bridge import binding_outputs

FRONTEND = "seonghyeonjo2/final-project:web-sha-abcdef0@sha256:" + "a" * 64


def identity(services=SERVICES):
    outputs = binding_outputs(
        bucket="fixture-shop-data",
        services=services,
        scope={"serving": {"rec_model": [{"trial": "trial-1", "version": "v1"}]}},
    )
    return validate_binding("123456789012", "fixture-shop-data", {}, outputs)


def fixture():
    roles = {
        "control-plane": "controlplane",
        "postgresql-01": "primary",
        "postgresql-02": "replicas",
        "postgresql-03": "replicas",
    }
    roles.update({f"k8s-0{i}": "workers" for i in range(1, 5)})
    roles.update({f"kafka-0{i}": "kafka" for i in range(1, 4)})
    nodes = {
        name: {
            "role": role,
            "subnet_id": "subnet-fixture",
            "expected_vcpus": 2,
            "expected_memory_gib": 8,
            "private_ip": f"192.0.2.{i}",
        }
        for i, (name, role) in enumerate(roles.items(), 1)
    }
    return {
        "domain": {"value": "example.cloudfront.net"},
        "storage": {"value": {"bucket": "fixture-shop-data", "region": REGION}},
        "instances": {"value": nodes},
    }


def resource(docs, kind, name):
    return next(
        d for d in docs if d["kind"] == kind and d["metadata"]["name"].startswith(name)
    )


class CloudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        images = patch.dict(
            os.environ, CLOUD_FRONTEND_IMAGE=FRONTEND, CLOUD_LIVE_RUN_ID=""
        )
        images.start()
        cls.addClassCleanup(images.stop)
        cls.binding = identity()
        cls.docs = dict(render(fixture(), cls.binding))

    def test_frontend_requires_gitops_reference(self):
        for image in (
            "",
            FRONTEND[:-1],
            FRONTEND.split("@")[0],
            FRONTEND[:-1] + "g",
            FRONTEND.replace("web-sha-abcdef0", "web-v2026122301"),
            FRONTEND.replace("web-", "api-"),
        ):
            with (
                self.subTest(image=image),
                patch.dict(os.environ, CLOUD_FRONTEND_IMAGE=image),
                self.assertRaisesRegex(ValueError, "CLOUD_FRONTEND_IMAGE"),
            ):
                next(render(fixture()))

    def test_storage_without_iam_skips_s3_workloads(self):
        self.assertEqual(
            set(dict(render(fixture()))), {"frontend", "prometheus-storage"}
        )

    def test_select_only_mlflow(self):
        docs = dict(render(fixture(), identity(["mlflow-artifact"])))
        self.assertEqual(
            set(docs),
            {
                "frontend",
                "prometheus-storage",
                "service-accounts",
                "mlflow",
                "live-decision",
                "live-redis-consumer",
            },
        )
        self.assertEqual(len(docs["service-accounts"]), 1)

    def test_separate_live_run_without_s3_or_iam(self):
        outputs = fixture()
        outputs["storage"]["value"]["bucket"] = ""
        with patch.dict(os.environ, CLOUD_LIVE_RUN_ID="live-2"):
            docs = dict(render(outputs))
            [dep] = docs["live-decision"]
            [consumer] = docs["live-redis-consumer"]
            self.assertEqual(consumer["metadata"]["name"], "live-redis-consumer")
            [worker] = consumer["spec"]["template"]["spec"]["containers"]
            values = {item["name"]: item for item in worker["env"]}
            for item in dep["spec"]["template"]["spec"]["containers"][0]["env"]:
                if item["name"] != "LIVE_STATE_TOPIC":
                    self.assertEqual(values[item["name"]], item)
            self.assertEqual(values["REFINED_TOPIC"]["value"], "rec_behavior_live_clean")
            self.assertEqual(
                values["DATA06_REDIS_URL"]["valueFrom"]["secretKeyRef"],
                {"name": "frontend-env", "key": "REDIS_URL"},
            )
            self.assertNotIn("envFrom", worker)
            args = worker["args"]
            for flag in ("--live-action-clock", "--redis-direct", "--benchmark-progress"):
                self.assertIn(flag, args)
            for flag, value in {
                "--redis-direct-offsets": "kafka",
                "--refined-topic": "$(REFINED_TOPIC)",
                "--run-id": "$(RUN_ID)",
                "--kafka": "$(KAFKA_BOOTSTRAP_SERVERS)",
                "--prediction-topic": "rec_conversion_request",
                "--prediction-input-calculator": "libs.features.redis_purchase_inputs:calculate",
                "--prediction-input-version": "sequence-input-v1",
            }.items():
                self.assertEqual(args[args.index(flag) + 1], value)
            env = dep["spec"]["template"]["spec"]["containers"][0]["env"]
            self.assertIn({"name": "RUN_ID", "value": "live-2"}, env)
            nodes = outputs["instances"]["value"]
            nodes["kafka-01"]["private_ip"] = nodes["kafka-02"]["private_ip"]
            with self.assertRaisesRegex(ValueError, "three Kafka"):
                dict(render(outputs))

    def test_reject_run_unsupported_by_direct_redis(self):
        with patch.dict(os.environ, CLOUD_LIVE_RUN_ID="live_web"):
            with self.assertRaisesRegex(ValueError, "Live Decision"):
                dict(render(fixture()))

    def test_live_backend_uses_live_id_without_changing_replay(self):
        with patch.dict(os.environ, CLOUD_LIVE_RUN_ID="live-web-2"):
            docs = dict(render(fixture(), self.binding))
        runtime = resource(docs["backend"], "ConfigMap", "backend-runtime-")
        self.assertEqual(runtime["data"]["REC_FALLBACK_LIVE_RUN_ID"], "live-web-2")
        training = resource(docs["airflow"], "ConfigMap", "airflow-training")
        self.assertEqual(training["data"]["REPLAY_RUN_ID"], self.binding[1]["run"])

    def test_invalid_live_topic_is_rejected(self):
        with (
            patch.dict(os.environ, CLOUD_LIVE_RUN_ID="bad/run"),
            self.assertRaisesRegex(ValueError, "Live Decision"),
        ):
            dict(render(fixture()))

    def test_cloud_nodeport_targets_standalone_envoy(self):
        svc = resource(self.docs["frontend"], "Service", "frontend-nodeport")["spec"]
        self.assertEqual(svc["externalTrafficPolicy"], "Local")
        self.assertEqual(svc["type"], "NodePort")
        self.assertEqual(svc["selector"], {"app": "frontend-envoy"})
        self.assertEqual(svc["ports"][0]["port"], 80)
        self.assertEqual(svc["ports"][0]["protocol"], "TCP")
        upstream = resource(self.docs["frontend"], "Service", "frontend-headless")[
            "spec"
        ]
        self.assertEqual(upstream["clusterIP"], "None")
        self.assertEqual(upstream["selector"], {"app": "frontend"})
        self.assertEqual(upstream["ports"][0]["port"], 8080)
        self.assertEqual(upstream["ports"][0]["targetPort"], 8080)
        self.assertEqual(svc["ports"][0]["nodePort"], 30080)
        self.assertEqual(svc["ports"][0]["targetPort"], 8080)
        self.assertNotIn("NodePort", yaml.safe_dump(resources("frontend")))

    def test_django_receives_the_cloudfront_protocol(self):
        front = self.docs["frontend"]
        nginx = resource(front, "ConfigMap", "frontend-nginx")["data"]["default.conf"]
        self.assertIn("X-Forwarded-Proto $http_cloudfront_forwarded_proto", nginx)
        hosts = resource(front, "ConfigMap", "cloud-viewer")["data"]["hosts"]
        self.assertTrue(hosts.startswith("example.cloudfront.net,"))
        self.assertIn("DJANGO_TRUST_PROXY_HEADERS", yaml.safe_dump(front))

    def test_storage_can_be_deferred(self):
        outputs = fixture()
        outputs["storage"]["value"]["bucket"] = None
        docs = dict(render(outputs))
        self.assertEqual(set(docs), {"frontend", "prometheus-storage"})
        storage = docs["prometheus-storage"]
        self.assertEqual(len(storage), 2)
        sc = resource(storage, "StorageClass", "cloud-gp3")
        self.assertEqual(sc["provisioner"], "ebs.csi.aws.com")
        self.assertEqual(sc["parameters"], {"type": "gp3", "encrypted": "true"})
        self.assertEqual(sc["volumeBindingMode"], "WaitForFirstConsumer")
        pvc = resource(storage, "PersistentVolumeClaim", "prometheus-data")
        self.assertEqual(pvc["metadata"]["namespace"], "kube-system")
        self.assertEqual(pvc["spec"]["storageClassName"], sc["metadata"]["name"])
        self.assertEqual(pvc["spec"]["resources"]["requests"]["storage"], "5Gi")

    def test_conversion_worker_uses_cloud_backend_and_brokers(self):
        [deployment] = self.docs["conversion-request-worker"]
        self.assertEqual(deployment["spec"]["replicas"], 1)
        pod = deployment["spec"]["template"]["spec"]
        [worker] = pod["containers"]
        env = {item["name"]: item["value"] for item in worker["env"]}
        self.assertEqual(env["KAFKA_BOOTSTRAP_SERVERS"], "192.0.2.9:9092,192.0.2.10:9092,192.0.2.11:9092")
        self.assertEqual(env["CONVERSION_API_URL"], "http://backend/internal/conversion-predictions")
        self.assertEqual(env["CONVERSION_WORKER_TOPIC"], "rec_conversion_request")
        self.assertEqual(env["CONVERSION_WORKER_FAILED_TOPIC"], "rec_conversion_request_failed")
        self.assertEqual(env["CONVERSION_WORKER_GROUP_ID"], "rec_conversion_request")
        self.assertRegex(worker["image"], r":conversion-worker-sha-[0-9a-f]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(pod["volumes"][0]["secret"]["secretName"], "recommendation-token")

    def test_storage_uses_s3_without_local_keys(self):
        text = yaml.safe_dump(self.docs)
        for forbidden in (
            "team5-shop-test",
            "rustfs",
            "airflow-model-access",
            "jceks",
            ":9000",
            "instance-profile",
            "iaminstancecredentialsprovider",
            "aws_secret_access_key",
            "aws_access_key_id",
        ):
            self.assertNotIn(forbidden, text.lower())
        runtime = resource(self.docs["backend"], "ConfigMap", "backend-runtime")["data"]
        self.assertEqual(runtime["REC_BUNDLE_BUCKET"], "fixture-shop-data")
        self.assertEqual(runtime["CONVERSION_BUNDLE_BUCKET"], "fixture-shop-data")
        self.assertIn("s3://fixture-shop-data/rec/", text)
        self.assertIn("s3a://fixture-shop-data/checkpoints/", text)

    def test_delta_uses_web_identity_and_tls(self):
        data = resource(self.docs["delta"], "ConfigMap", "delta-storage")["data"]
        props = {
            e.findtext("name"): e.findtext("value")
            for e in ET.fromstring(data["core-site.xml"])
        }
        self.assertEqual(props["fs.s3a.connection.ssl.enabled"], "true")
        self.assertIn(
            "WebIdentityTokenFileCredentialsProvider",
            props["fs.s3a.aws.credentials.provider"],
        )
        self.assertEqual(props["fs.s3a.endpoint.region"], REGION)

    def test_spark_stays_suspended_with_cloud_brokers(self):
        for job in self.docs["spark-operator"]:
            self.assertTrue(job["spec"]["suspend"])
            self.assertIn(
                "192.0.2.9:9092,192.0.2.10:9092,192.0.2.11:9092", yaml.safe_dump(job)
            )

    def test_airflow_uses_task_scoped_identity_in_cloud(self):
        cfg = resource(self.docs["airflow"], "ConfigMap", "airflow-training")["data"]
        self.assertEqual(cfg["MODEL_STORAGE_AUTH"], "web-identity")
        self.assertEqual(cfg["MODEL_BUCKET"], "fixture-shop-data")
        dag = resource(self.docs["airflow"], "ConfigMap", "airflow-dag")["data"][
            "common_model_retraining.py"
        ]
        compile(dag, "common_model_retraining.py", "exec")
        self.assertIn("training-register", dag)
        self.assertIn("model-promote", dag)
        scheduler = resource(self.docs["airflow"], "Deployment", "airflow")
        self.assertNotIn("AWS_ROLE_ARN", yaml.safe_dump(scheduler))

    def test_colocated_redis_and_ssh_jump(self):
        inv = inventory("cloud", fixture()["instances"]["value"], "192.0.2.50")["all"][
            "children"
        ]["cloud"]
        self.assertEqual(
            list(inv["children"]["redis_servers"]["hosts"]), ["postgresql-01"]
        )
        self.assertEqual(len(inv["children"]["workers"]["hosts"]), 4)
        self.assertIn(
            "ProxyJump=ubuntu@192.0.2.50", inv["vars"]["ansible_ssh_common_args"]
        )

    def test_hybrid_inventory_is_independent(self):
        nodes = {
            "training": {
                "role": "training",
                "expected_vcpus": 4,
                "expected_memory_gib": 16,
                "private_ip": "192.0.2.3",
            }
        }
        inv = inventory("hybrid", nodes, "192.0.2.50")["all"]["children"]["hybrid"]
        self.assertEqual(list(inv["children"]), ["training"])

    def test_reject_unsafe_jump(self):
        with self.assertRaises(ValueError):
            inventory("cloud", fixture()["instances"]["value"], "not-an-address")

    def test_optional_daily_release_uses_day_close_identity(self):
        image = "example.invalid/task@sha256:" + "a" * 64
        task = daily_release(
            {"bucket": "fixture-shop-data", "kafka": "", "accounts": self.binding[0]},
            image,
        )
        pod = task["data"]["daily-task.yaml"]
        self.assertIn(image, pod)
        self.assertNotIn("airflow-model-access", pod)
        self.assertIn("team5-day-close", pod)

    def test_no_alb_in_cloud(self):
        cloud = Path(__file__).parent / "environments/cloud"
        self.assertNotIn("modules/alb", (cloud / "main.tf").read_text(encoding="utf-8"))
