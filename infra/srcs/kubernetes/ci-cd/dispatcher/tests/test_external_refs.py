import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO
import external_refs as refs

RULES = {"applications": {"example": "apps/example"}, "configMaps": {"example": ["runtime"]},
         "externalConfigMaps": {"pipeline": ["pipeline-config"]}}


def pod(**extra):
    return dict(kind="Pod", metadata={"name": "test"}, spec=dict(containers=[{}], **extra))


def collect(*docs):
    return refs.requirements({"example": docs}, RULES)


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

    def test_materials_owned_by_external_training(self):
        rules = dict(applications={"airflow": "apps/airflow"}, configMaps={"airflow": ["airflow-config"]},
                     externalConfigMaps={"airflow": ["airflow-training"]})
        cm = dict(kind="ConfigMap", metadata=dict(name="airflow-config"), data={})
        obj = pod()
        base = obj["spec"]["containers"][0]
        base["envFrom"] = [dict(configMapRef=dict(name="airflow-training"))]
        rendered = {"airflow": [cm, obj]}
        self.assertIn(("configmap", "airflow-training", False), refs.requirements(rendered, rules))
        for target in ({"data": {"ML_REPLAY_MATERIALS_PATH": "shadow"}},
                       {"binaryData": {"ML_REPLAY_MATERIALS_SHA256": "shadow"}}):
            with patch.dict(cm, target), self.assertRaisesRegex(ValueError, "airflow-training"):
                refs.requirements(rendered, rules)
        with patch.dict(base, env=[dict(name="ML_REPLAY_MATERIALS_SHA256_PATH", value="shadow")]), \
                self.assertRaisesRegex(ValueError, "airflow-training"):
            refs.requirements(rendered, rules)
        for secret in ("airflow-metadata", "airflow-model-access"):
            with self.assertRaisesRegex(ValueError, "airflow-training"):
                refs.verify({("secret", secret, False): {"key"}}, lambda *_: {"key", "ML_REPLAY_MATERIALS_PATH"})

    def test_managed(self):
        cm = dict(kind="ConfigMap", metadata=dict(name="runtime-abcdefgh12"), data=dict(PORT="8080"))
        obj = pod()
        ref = dict(name="runtime-abcdefgh12", key="PORT")
        obj["spec"]["containers"][0]["env"] = [dict(valueFrom=dict(configMapKeyRef=ref))]
        self.assertEqual(collect(cm, obj), {})
        ref["key"] = "MISSING"
        with self.assertRaises(ValueError):
            collect(cm, obj)

    def test_payment_keys_are_not_shared(self):
        with self.assertRaises(ValueError):
            refs.verify({("secret", "frontend-env", False): set()}, lambda *_: {"TOSS_SECRET_KEY"})
        for key in refs.TOSS_KEYS:
            value = dict(secretKeyRef=dict(name=refs.TOSS_SECRET_RESOURCE_NAME, key=key, optional=True))
            sidecar = dict(name="envoy", env=[dict(name=key, valueFrom=value)])
            with self.assertRaises(ValueError):
                list(refs.references(dict(containers=[sidecar])))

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
            refs.guard(cd, ".", ["example"], "a"*40, "b"*40)
            self.assertEqual(cd.remote.call_args.args[-1], "b"*40)
            self.assertEqual(cd.kube.call_args.args, ("get", "secret", "team5-dockerhub",
                                                     "--ignore-not-found", "-o", refs.KEYS))
            cd.kube.return_value = "wrong-key\n"
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["example"], "a"*40, "b"*40)
            cd.kube.side_effect = RuntimeError("private-error")
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["example"], "a"*40, "b"*40)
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
        self.consumer = dict(name="KAFKA_BOOTSTRAP_SERVERS", value="offline.invalid:9092")
        self.sources = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name="nov-full-20261212-run", key=k)))
                        for k in refs.RUN_FIELDS]
        self.client.get.return_value = dict(spec=dict(template=dict(spec=dict(containers=[
            dict(name="redis-consumer", env=[self.consumer, *self.sources])]))))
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
        refs.guard(self.client, ".", self.apps, "a"*40, "b"*40, jobs=refs.JobTarget(image))

    def test_dedicated_replay_uses_approved_job_evidence(self):
        self.client.get.side_effect = lambda kind, name: (
            self.client.get.return_value if name == "redis-consumer" else
            dict(spec=dict(replicas=0), metadata=dict(generation=1), status=dict(observedGeneration=1)))
        template = self.client.get.return_value["spec"]["template"]
        template["metadata"] = {"annotations": {"team5.io/replay-run": "offline-1"}}
        fields = (*refs.RUN_FIELDS, "DATA06_DECISION_ID_RETENTION_SECONDS", "DATA06_STARTING_OFFSETS_JSON")
        env = template["spec"]["containers"][0]["env"]
        env[1:] = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name="redis-consumer-run", key=k)))
                   for k in fields]
        self.maps["airflow-training"].update(REPLAY_INTERVAL_HOURS="6", REPLAY_FIRST_CUTOFF_UTC="2019-11-27T00:00:00Z")
        self.maps["nov-full-20261212-run"]["RUN_ID"] = "old"
        with patch.dict(os.environ, CD_GITOPS_ENABLED="true", CD_REPLAY_RUN_ID="offline-1", CD_STREAM_RUN_ID="old"):
            self.check(self.image)
            with patch.dict(os.environ, CD_JOB_EVIDENCE="{}"), self.assertRaises(RuntimeError):
                self.check(self.image)
            del template["metadata"]["annotations"]
            with self.assertRaises(RuntimeError):
                self.check(self.image)

    def test_idle_template_only_keeps_static_checks(self):
        def update(image=self.image):
            refs.guard(self.client, ".", self.apps, "a"*40, "b"*40, jobs=refs.JobTarget(image, templates_only=True))

        self.maps["airflow-training"] = {}
        self.maps["nov-full-20261212-run"]["RUN_ID"] = "other"
        self.keys.pop("fallback-publisher")
        self.keys.pop("fixture-redis")
        with patch.dict(os.environ, CD_JOB_EVIDENCE="", CD_STREAM_RUN_ID=""):
            update()
            with self.assertRaises(RuntimeError):
                self.check(self.image)
            with self.assertRaises(RuntimeError):
                update(None)  # Old image requires the legacy code even during rollback.
            for name in ("team5-dockerhub", "delta-rustfs-credentials", "delta-storage"):
                with patch.dict(self.keys, {name: []}), self.assertRaises(RuntimeError):
                    update()
            self.phase = "Pending"
            with self.assertRaises(RuntimeError):
                update()

    def test_template_only_requires_an_approved_idle_image_plan(self):
        import gitops_main as main
        apps = {"day-close": dict(action="sync", template_only=True, images={"day-close": self.image})}
        plan = dict(applications=apps)
        with patch.object(main.policy_checks, "enforce", return_value="ALLOW") as enforce:
            self.assertTrue(main.idle_templates(self.client, apps, plan))
            enforce.assert_called_once_with(self.client, plan, app="day-close")
            self.assertFalse(main.idle_templates(self.client, apps, dict(plan, kind="config-release")))
            for result in ("WAIT", "BLOCK", None):
                enforce.return_value = result
                with self.assertRaises(RuntimeError):
                    main.idle_templates(self.client, apps, plan)
            apps["day-close"]["images"] = {}
            with self.assertRaises(RuntimeError):
                main.idle_templates(self.client, apps, plan)

    def test_spark_publisher_skips_only_fallback_credentials(self):
        self.keys.pop("fallback-publisher")
        with self.assertRaises(RuntimeError):
            self.check(self.image)
        for mode in (False, "true", 1, None):
            with self.subTest(mode=mode), patch.dict(os.environ, CD_JOB_EVIDENCE=json.dumps(
                    dict(self.proof, spark_publisher=mode))), self.assertRaises(RuntimeError):
                self.check(self.image)
        with patch.dict(os.environ, CD_JOB_EVIDENCE=json.dumps(dict(self.proof, spark_publisher=True))):
            self.check(self.image)
            for name in ("delta-rustfs-credentials", "fixture-redis"):
                with patch.dict(self.keys, {name: []}), self.assertRaises(RuntimeError):
                    self.check(self.image)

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

    def test_replay_brokers_must_match_consumer(self):
        self.consumer["value"] = "other.invalid:9092"
        with self.assertRaises(RuntimeError):
            self.check(self.image)
        self.assertNotIn("other.invalid", str(self.client.audit.call_args_list))
        for brokers in ("bad-host", "fixture:0", "fixture:65536", "a:1,,b:2", "user:pw@host:9092"):
            self.consumer["value"] = brokers
            self.maps["pipeline-config"]["KAFKA_BOOTSTRAP_SERVERS"] = brokers
            with self.subTest(brokers=brokers), self.assertRaises(RuntimeError):
                self.check(self.image)
        self.consumer["value"] = "a:9092,b:9092"
        self.maps["pipeline-config"]["KAFKA_BOOTSTRAP_SERVERS"] = "b:9092,a:9092"
        self.check(self.image)

    def test_consumer_inputs_must_use_checked_configmaps(self):
        with patch.dict(self.sources[0], name="RUN_ID", value="fixed", clear=True), self.assertRaises(RuntimeError):
            self.check(self.image)
        with patch.dict(self.sources[0]["valueFrom"]["configMapKeyRef"], name="unverified"), self.assertRaises(RuntimeError):
            self.check(self.image)
        broker_ref = dict(name="pipeline-config", key=refs.BROKERS)
        with patch.dict(self.consumer, name=refs.BROKERS, valueFrom=dict(configMapKeyRef=broker_ref), clear=True):
            self.check(self.image)
            broker_ref["optional"] = True
            with self.assertRaises(RuntimeError):
                self.check(self.image)

    def test_job_id_reservations_and_path(self):
        for run in ("base", "current", "trailing-"):
            for key in ("redis-consumer-run", "nov-full-20261212-run"):
                self.maps[key]["RUN_ID"] = run
            self.maps["airflow-training"]["REPLAY_RUN_ID"] = run
            data = dict(self.proof, replay_run_id=run, workload_path=f"releases/{run}/workload.parquet")
            with patch.dict(os.environ, CD_STREAM_RUN_ID=run, CD_JOB_EVIDENCE=json.dumps(data)), self.assertRaises(RuntimeError):
                self.check(self.image)

    def test_batch_stages_use_run_annotations_and_required_dependencies(self):
        for variant in ("run", "fixed", "publisher", "optional", "delta"):
            doc = yaml.safe_load(self.docs["day-close"])
            job = yaml.safe_load(doc["data"]["job.yaml"])
            template = job["spec"]["template"]
            pod = template["spec"]
            publish, = pod["containers"]
            if variant == "run":
                pod["initContainers"][1]["env"][0] = dict(name="RUN_ID", value="private-fixture")
            elif variant == "fixed":
                template["metadata"]["annotations"]["day-close.team5.io/run-id"] = "old"
            elif variant == "publisher":
                publish.pop("envFrom")
            elif variant == "optional":
                publish["envFrom"][0]["secretRef"]["optional"] = True
            else:
                publish["env"] = [e for e in publish["env"] if e["name"] != "DATA06_SILVER_DELTA_URI"]
            doc["data"]["job.yaml"] = yaml.safe_dump(job)
            with patch.dict(self.docs, {"day-close": yaml.safe_dump(doc)}), self.subTest(variant=variant):
                with self.assertRaises(RuntimeError):
                    self.check(self.image)
        self.assertNotIn("private-fixture", str(self.client.audit.call_args_list))

    def test_redis_secret_cannot_lose_required_keys(self):
        self.apps = ["day-close"]
        publisher = "fallback-publisher"
        proof = dict(self.proof, online_redis_secret=publisher)
        with patch.dict(os.environ, CD_JOB_EVIDENCE=json.dumps(proof)):
            with self.assertRaises(RuntimeError):
                self.check(self.image)
            self.keys[publisher].append("REDIS_URL")
            self.check(self.image)

    def test_job_snapshot_uses_selected_settings_and_key_names(self):
        proof = dict(self.proof, delta_state_phase="Bound", secret_keys=self.keys,
                     configmaps={"delta-storage": self.keys["delta-storage"],
                                 "day-batch-redis-14e677942425": sorted(refs.BATCH_CODE)})
        day = {"day-close": [yaml.safe_load(self.docs["day-close"])]}
        refs.job_snapshot(day, self.maps, proof, "offline-1", None)
        for key in ("airflow-training", "redis-consumer-run", "nov-full-20261212-run"):
            with patch.dict(self.maps, {key: {}}), self.assertRaises(ValueError):
                refs.job_snapshot(day, self.maps, proof, "offline-1", None)
        for missing in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            with patch.dict(self.keys, {"fallback-publisher": [missing]}), self.assertRaises(ValueError):
                refs.job_snapshot(day, self.maps, proof, "offline-1", None)
        self.assertFalse(self.client.mock_calls)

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
