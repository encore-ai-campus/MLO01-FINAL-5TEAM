import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO
import external_refs as refs

RULES = {"applications": {"frontend": "apps/frontend"}, "configMaps": {"frontend": ["runtime"]},
         "externalConfigMaps": {"pipeline": ["pipeline-config"]}}


def pod(**extra):
    return dict(kind="Pod", metadata={"name": "test"}, spec=dict(containers=[{}], **extra))


def collect(*docs):
    return refs.requirements({"frontend": docs}, RULES)


class References(unittest.TestCase):
    def test_nested(self):
        template = pod(imagePullSecrets=[dict(name="team5-dockerhub")],
                       initContainers=[dict(envFrom=[dict(secretRef=dict(name="frontend-env"))])])
        for key in ("daily-task.yaml", "pod_template_file.yaml", "job.yaml"):
            inner = template if key != "job.yaml" else dict(kind="Job", metadata={}, spec=dict(template=template))
            needed = collect(dict(kind="ConfigMap", metadata=dict(name="runtime"), data={key: yaml.safe_dump(inner)}))
            self.assertIn("REDIS_URL", needed["secret", "frontend-env", False])
            self.assertEqual(needed["secret", "team5-dockerhub", False], {".dockerconfigjson"})

    def test_projected_and_subpath(self):
        obj = pod(volumes=[dict(name="keys", projected=dict(sources=[
            dict(secret=dict(name="recommendation-token", items=[dict(key="recommendation_token", path="alias")]))])),
            dict(name="code", configMap=dict(name="pipeline-config"))])
        obj["spec"]["containers"][0]["volumeMounts"] = [dict(name="code", subPath="loader.py")]
        needed = collect(obj)
        self.assertEqual(needed["secret", "recommendation-token", False], {"recommendation_token"})
        self.assertEqual(needed["configmap", "pipeline-config", False], {"loader.py"})

    def test_unknown_and_wrong_key(self):
        for field, name, key in (("secretKeyRef", "frontend-env", "unknown"),
                                 ("secretKeyRef", "other", "REDIS_URL"),
                                 ("configMapKeyRef", "pipeline-typo", "RUN_ID")):
            obj = pod()
            obj["spec"]["containers"][0]["env"] = [dict(valueFrom={field: dict(name=name, key=key)})]
            with self.assertRaises(ValueError):
                collect(obj)

    def test_managed(self):
        cm = dict(kind="ConfigMap", metadata=dict(name="runtime-abcdefgh12"), data=dict(PORT="8080"))
        obj = pod()
        ref = dict(name="runtime-abcdefgh12", key="PORT")
        obj["spec"]["containers"][0]["env"] = [dict(valueFrom=dict(configMapKeyRef=ref))]
        self.assertEqual(collect(cm, obj), {})
        ref["key"] = "MISSING"
        with self.assertRaises(ValueError):
            collect(cm, obj)

    def test_optional_cannot_hide_required(self):
        optional = ("secret", "recommendation-token", True)
        required = ("secret", "recommendation-token", False)
        lookup = Mock(return_value=set())
        self.assertEqual(len(refs.verify({optional: {"recommendation_token"}}, lookup)), 1)
        with self.assertRaises(ValueError):
            refs.verify({optional: set(), required: {"recommendation_token"}}, lookup)
        lookup.reset_mock()
        lookup.return_value = {"recommendation_token"}
        self.assertEqual(refs.verify({optional: set(), required: {"recommendation_token"}}, lookup), [])
        lookup.assert_called_once()

    def test_remote_only_key_names(self):
        cd = Mock()
        cd.remote.return_value = yaml.safe_dump(pod(imagePullSecrets=[dict(name="team5-dockerhub")]))
        cd.kube.return_value = ".dockerconfigjson\n"
        with patch.object(refs.subprocess, "check_output", return_value=yaml.safe_dump(RULES)):
            refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            self.assertEqual(cd.remote.call_args.args[-1], "b"*40)
            self.assertEqual(cd.kube.call_args.args, ("get", "secret", "team5-dockerhub",
                                                     "--ignore-not-found", "-o", refs.KEYS))
            cd.kube.return_value = "wrong-key\n"
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            cd.kube.side_effect = RuntimeError("private-error")
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            self.assertNotIn("private-error", str(cd.audit.call_args_list))

    def test_namespace_and_secret_doc(self):
        obj = pod()
        obj["metadata"]["namespace"] = "other"
        for doc in (obj, dict(kind="Secret", metadata={})):
            with self.assertRaises(ValueError):
                collect(doc)


class JobReferences(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.apps = ["replay", "day-close"]
        docs = {app: subprocess.check_output(["kubectl", "kustomize", str(ARGO.parent.parent/app)])
                for app in self.apps}
        self.docs = docs
        self.client.remote.side_effect = lambda *args: docs[args[3]]
        rules = dict(applications=self.apps, configMaps={app: [app+"-template"] for app in self.apps},
                     externalConfigMaps={"pipeline": ["redis-consumer-run", "pipeline-config", "delta-storage"]})
        self.enterContext(patch.object(refs.subprocess, "check_output", return_value=yaml.safe_dump(rules)))
        run = dict(RUN_ID="offline-1", ACTION_TOPIC="input", REFINED_TOPIC="output", DATA06_REPLAY_SPEED="1")
        self.maps = {"redis-consumer-run": run, "nov-full-20261212-run": run.copy(),
                     "pipeline-config": {"KAFKA_BOOTSTRAP_SERVERS": "offline.invalid:9092"},
                     "airflow-training": {"REPLAY_RUN_ID": "offline-1"}}
        self.keys = {"delta-storage": ["core-site.xml", "DATA06_SILVER_DELTA_URI"],
                     "fixture-redis": ["REDIS_URL"], "team5-dockerhub": [".dockerconfigjson"],
                     "delta-rustfs-credentials": ["rustfs-spark.jceks"],
                     "fallback-publisher": ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"]}
        self.phase = "Bound"
        self.client.kube.side_effect = self.lookup
        self.proof = dict(replay_run_id="offline-1", workload_path="releases/offline-1/workload.parquet",
                          release_template=True, online_redis_secret="fixture-redis")
        self.enterContext(patch.dict(os.environ, CD_STREAM_RUN_ID="offline-1",
                                     CD_JOB_EVIDENCE=json.dumps(self.proof)))
        self.image = "seonghyeonjo2/final-project:daily-batch-sha-abcdef0@sha256:" + "a"*64

    def lookup(self, verb, kind, name, *args):
        self.assertEqual(verb, "get")
        if kind == "pvc":
            self.assertEqual(name, "delta-state")
            return self.phase
        if kind == "secret":
            self.assertEqual(args[-1], refs.KEYS)
        if "--ignore-not-found" in args:
            return "\n".join(self.keys.get(name, self.maps.get(name, {})))
        return json.dumps(self.maps[name])[1:-1]

    def check(self, image):
        refs.guard(self.client, ".", self.apps, "a"*40, "b"*40, day_image=image)

    def test_promotion_and_legacy_recovery(self):
        self.check(self.image)
        with self.assertRaises(RuntimeError):
            self.check(None)
        self.keys["day-batch-redis-14e677942425"] = [
            "run.py", "boundary_coverage.py", "boundary_evidence.py", "boundary_publish.py",
            "online_commit.py", "daily_interest.py"]
        self.check(None)
        self.keys["day-batch-redis-14e677942425"].pop()
        with self.assertRaises(RuntimeError):
            self.check(None)

    def test_missing_resources(self):
        for name in self.keys:
            with self.subTest(name=name), patch.dict(self.keys, {name: []}), self.assertRaises(RuntimeError):
                self.check(self.image)
        self.phase = "Pending"
        with self.assertRaises(RuntimeError):
            self.check(self.image)

    def test_wrong_template(self):
        for original, other in ((b"delta-state", b"wrong-claim"), (b"workload.parquet", b"other.parquet"),
                                (b"key: RUN_ID", b"key: ACTION_TOPIC")):
            bad = self.docs["replay"].replace(original, other)
            self.assertNotEqual(bad, self.docs["replay"])
            with patch.dict(self.docs, replay=bad), self.assertRaises(RuntimeError):
                self.check(self.image)

    def test_pending_evidence(self):
        import pending_cd
        with patch.dict(os.environ, CD_GITOPS_ENABLED="true"):
            baseline = pending_cd.settings()
            with patch.dict(os.environ, CD_JOB_EVIDENCE="{}"):
                self.assertNotEqual(baseline, pending_cd.settings())

    def test_settings(self):
        for name, key, value in (("airflow-training", "REPLAY_RUN_ID", "wrong"),
                                 ("pipeline-config", "KAFKA_BOOTSTRAP_SERVERS", " "),
                                 ("redis-consumer-run", "ACTION_TOPIC", "new")):
            with patch.dict(self.maps[name], {key: value}), self.assertRaises(RuntimeError):
                self.check(self.image)
        for key, value in (("DATA06_REPLAY_SPEED", "nan"), ("DATA06_REPLAY_SPEED", "18"),
                           ("DATA06_REPLAY_SPEED", "bad-speed"), ("ACTION_TOPIC", "output")):
            with patch.dict(self.maps["redis-consumer-run"], {key: value}), patch.dict(
                    self.maps["nov-full-20261212-run"], {key: value}), self.assertRaises(RuntimeError):
                self.check(self.image)
        self.assertNotIn("bad-speed", str(self.client.audit.call_args_list))

    def test_evidence_scope(self):
        for key in self.proof:
            proof = self.proof.copy()
            del proof[key]
            with patch.dict(os.environ, CD_JOB_EVIDENCE=json.dumps(proof)), self.assertRaises(RuntimeError):
                self.check(self.image)
        for app, key in (("replay", "workload_path"), ("day-close", "release_template")):
            self.apps = [app]
            proof = {key: self.proof[key], "replay_run_id": "offline-1"}
            if app == "day-close":
                proof["online_redis_secret"] = "fixture-redis"
            with patch.dict(os.environ, CD_JOB_EVIDENCE=json.dumps(proof)):
                self.check(self.image)
