"""Offline integration checks. No kubeconfig, credentials or backend required."""

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml
from scripts.identity_bridge import SERVICES, validate_binding
from scripts.inventory import inventory
from scripts.render import REGION, daily_release, render, resources
from test_identity_bridge import binding_outputs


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
        cls.binding = identity()
        cls.docs = dict(render(fixture(), cls.binding))

    def test_storage_without_iam_skips_s3_workloads(self):
        self.assertEqual(
            set(dict(render(fixture()))), {"frontend", "prometheus-storage"}
        )

    def test_select_only_mlflow(self):
        docs = dict(render(fixture(), identity(["mlflow-artifact"])))
        self.assertEqual(
            set(docs), {"frontend", "prometheus-storage", "service-accounts", "mlflow"}
        )
        self.assertEqual(len(docs["service-accounts"]), 1)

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
