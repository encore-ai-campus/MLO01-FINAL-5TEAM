"""Offline contracts for the live writer and the recommendation API reader."""
import json
from pathlib import Path
import unittest

import yaml

from infra.srcs.support.rustfs.fallback_read_policy import SID, extend_policy


SRC = Path(__file__).resolve().parents[1] / "srcs"
LIVE = SRC / "kubernetes/live-spark-decision"
POLICY = SRC / "support/rustfs/rec-model-serving-policy.json"


class LiveDecisionTest(unittest.TestCase):
    def setUp(self):
        self.config, self.deployment = yaml.safe_load_all((LIVE / "decision.yaml").read_bytes())
        self.pod = self.deployment["spec"]["template"]["spec"]
        self.driver, = self.pod["containers"]
        self.args = self.driver["args"]
        self.env = {e["name"]: e for e in self.driver["env"]}

    def test_single_live_writer(self):
        self.assertEqual(yaml.safe_load((LIVE / "kustomization.yaml").read_bytes())["resources"],
                         ["decision.yaml"])
        self.assertEqual(self.deployment["metadata"], {"name": "live-spark-decision", "namespace": "default"})
        spec = self.deployment["spec"]
        self.assertEqual((spec["replicas"], spec["strategy"]["type"]), (1, "Recreate"))
        self.assertIn("--live-action-clock", self.args)
        self.assertIn("--decision-inline-metadata", self.args)
        for flag, value in [("--trigger", "100 milliseconds"), ("--stage", "decision"),
                            ("--decision-state-partitions", "2"),
                            ("--judge-run-id", "live-web-20261214-judge-inline-v2")]:
            self.assertEqual(self.args.count(flag), 1)
            self.assertEqual(self.args[self.args.index(flag) + 1], value)
        self.assertEqual(self.env["DATA06_CHECKPOINT_ROOT"]["value"],
                         "s3a://team5-shop-test/checkpoints/data08-crossvm/live-inline-v2")
        for key in ("RUN_ID", "ACTION_TOPIC", "REFINED_TOPIC", "DATA06_STARTING_OFFSETS_JSON"):
            self.assertEqual(self.env[key]["valueFrom"]["configMapKeyRef"],
                             {"name": "live-web-20261214-run", "key": key})
        state = next(m for m in self.driver["volumeMounts"] if m["name"] == "state")
        self.assertEqual(state["subPath"], "live-inline-v2-20261214")

    def test_spark_settings(self):
        opts = [self.args[i + 1] for i, arg in enumerate(self.args) if arg == "--conf"]
        conf = dict(item.split("=", 1) for item in opts)
        self.assertEqual(len(conf), len(opts))
        for key, value in {
            "spark.sql.codegen.wholeStage": "false", "spark.sql.codegen.factoryMode": "NO_CODEGEN",
            "spark.locality.wait": "0s", "spark.hadoop.fs.s3a.connection.keepalive": "true",
            "spark.hadoop.fs.s3a.connection.establish.timeout": "2s",
            "spark.hadoop.fs.s3a.connection.idle.time": "180s",
            "spark.hadoop.fs.s3a.connection.ttl": "900s",
            "spark.sql.streaming.checkpointFileManagerClass": "team5.live.DirectCheckpoint",
            "spark.hadoop.spark.sql.streaming.checkpointFileManagerClass": "team5.live.DirectCheckpoint",
            "spark.kubernetes.container.image": "$(SPARK_IMAGE)",
            "spark.kubernetes.executor.request.cores": "2",
        }.items():
            self.assertEqual(conf[key], value)
        self.assertEqual(self.driver["resources"]["requests"]["cpu"], "1")
        resources = dict(line.split() for line in self.config["data"]["spark-resources.conf"].splitlines())
        self.assertEqual(resources["spark.kubernetes.driver.request.cores"], "1")
        self.assertEqual(resources["spark.kubernetes.executor.request.cores"], "2")
        self.assertEqual(resources["spark.executor.instances"], "1")

    def test_pinned_image_and_mounts(self):
        image = self.driver["image"]
        self.assertRegex(image, r":spark-stream-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}$")
        self.assertNotIn("spark-stream-sha-38d0e69", image)
        self.assertEqual(self.env["SPARK_IMAGE"]["value"], image)
        self.assertIs(self.config["immutable"], True)
        config = next(v for v in self.pod["volumes"] if v["name"] == "resources")
        self.assertEqual(config["configMap"]["name"], self.config["metadata"]["name"])
        executor = yaml.safe_load(self.config["data"]["decision-executor.yaml"])["spec"]
        for pod in (self.pod, executor):
            self.assertEqual(pod["nodeSelector"]["kubernetes.io/hostname"], "k8s-02")
            manager = next(v for v in pod["volumes"] if v["name"] == "live-manager")
            self.assertEqual(manager["configMap"]["name"], "live-cp-81e6d0ad1c")
            mounts = pod["containers"][0]["volumeMounts"]
            self.assertFalse(any(m["mountPath"].startswith("/opt/data06") for m in mounts))
            self.assertIn("/opt/spark/jars/team5-manager.jar", [m["mountPath"] for m in mounts])


class FallbackPolicyTest(unittest.TestCase):
    def setUp(self):
        self.base = json.loads(POLICY.read_bytes())
        self.version = "pop-20191102T000000Z-r1"

    def test_only_exact_gets_and_no_duplicate_grants(self):
        old = self.base["Statement"][-1]
        prefix = "arn:aws:s3:::team5-shop-test/fallback/"
        keys = ["manifest.json", self.version + "/popular.json", self.version + "/popular.json.sha256"]
        self.assertEqual(old["Sid"], SID)
        self.assertEqual(old["Action"], ["s3:GetObject"])
        original = set(old["Resource"])
        self.assertTrue({prefix + "rehearsal-20261211b/" + k for k in keys} <= original)
        candidate = extend_policy(self.base, "new-run", [self.version])
        self.assertEqual(candidate["Statement"][:-1], self.base["Statement"][:-1])
        self.assertEqual(candidate["Statement"][-1], {
            **old, "Resource": sorted(original | {prefix + "new-run/" + k for k in keys})})
        self.assertEqual(extend_policy(candidate, "new-run", [self.version]), candidate)
        self.assertEqual(set(old["Resource"]), original)

    def test_first_grant_and_multiple_publications(self):
        base = {"Statement": self.base["Statement"][:-1]}
        versions = [self.version, "pop-20191103T000000Z-r12"]
        result = extend_policy(base, "new-run", versions)
        self.assertEqual(len(result["Statement"][-1]["Resource"]), 5)
        self.assertEqual(result["Statement"][:-1], base["Statement"])

    def test_reject_unsafe_input(self):
        for policy in ({}, {"Statement": {}}, {"Statement": ["invalid"]}):
            with self.assertRaises(ValueError):
                extend_policy(policy, "new-run", [self.version])
        for run in ("", "base", "current", "../a", "*", "a?", "a/", "a" * 64):
            with self.subTest(run=run), self.assertRaises(ValueError):
                extend_policy(self.base, run, [self.version])
        for version in ("*", self.version + "/other", "pop-20190230T000000Z-r1",
                        "pop-20191102T000001Z-r1", "pop-20191102T000000Z-r0"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                extend_policy(self.base, "new-run", [version])
        old = self.base["Statement"][-1]
        for statements in ([old, old], [{**old, "Action": ["s3:PutObject"]}],
                           [{**old, "Resource": ["arn:aws:s3:::team5-shop-test/fallback/*"]}]):
            with self.assertRaises(ValueError):
                extend_policy({"Statement": statements}, "new-run", [self.version])
