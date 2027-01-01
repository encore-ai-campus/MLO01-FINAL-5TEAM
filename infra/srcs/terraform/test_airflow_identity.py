"""Exercise the rendered executor overrides with model doubles, without Airflow or a cluster."""

import ast
import runpy
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

DAGS = Path(__file__).resolve().parents[1] / "kubernetes/airflow/dags"
TRAINING = (DAGS / "common_model_retraining.py").read_text(encoding="utf8")
REPLAY = (DAGS / "replay_automation.py").read_text(encoding="utf8")
ACCOUNTS = {
    role: {
        "namespace": "default",
        "service_account": "team5-" + role,
        "role_arn": "arn:aws:iam::123456789012:role/mlo430-cloud-" + role,
        "issuer": "https://d123.cloudfront.net/oidc",
        "token_file": "/var/run/secrets/aws/token",
        "audience": "sts.amazonaws.com",
        "region": "ap-northeast-2",
    }
    for role in ("quality-read", "training-register", "model-promote")
}
K8S = SimpleNamespace(
    **{
        name: SimpleNamespace
        for name in (
            "V1Container",
            "V1Pod",
            "V1PodSpec",
            "V1EnvVar",
            "V1VolumeMount",
            "V1Volume",
            "V1ProjectedVolumeSource",
            "V1VolumeProjection",
            "V1ServiceAccountTokenProjection",
            "V1SecretKeySelector",
            "V1EnvVarSource",
            "V1SecretVolumeSource",
            "V1ResourceRequirements",
        )
    }
)


def run_overrides(source, *, executor="KubernetesExecutor"):
    tree = ast.parse(source)
    compile(tree, "rendered_dag.py", "exec")
    # Execute only the rendered pod helper, replay worker and top-level executor guard.
    tree.body = [
        node
        for node in tree.body
        if isinstance(node, ast.If)
        or isinstance(node, ast.FunctionDef)
        and node.name in {"_cloud_task_pod", "worker", "export_run", "task_mounts"}
    ]
    training = defaultdict(lambda: SimpleNamespace(executor_config={"keep": True}))
    performance = defaultdict(lambda: SimpleNamespace(executor_config={}))
    ctx = {
        "os": SimpleNamespace(environ={"AIRFLOW__CORE__EXECUTOR": executor}),
        "common_model_retraining": SimpleNamespace(get_task=training.__getitem__),
        "performance_decline_retraining": SimpleNamespace(
            get_task=performance.__getitem__
        ),
        "k8s": K8S,
    }
    with (
        tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp,
        patch.dict("sys.modules", {"kubernetes.client": SimpleNamespace(models=K8S)}),
    ):
        script = Path(tmp) / "overrides.py"
        script.write_text(ast.unparse(tree), encoding="utf8")
        ctx = runpy.run_path(str(script), init_globals=ctx)
        if "worker" in ctx:
            return ctx["worker"](), ctx["worker"](daily=True)
    return training, performance


class AirflowIdentityTests(unittest.TestCase):
    def assert_role(self, pod, role):
        spec = pod.spec
        self.assertEqual(spec.service_account_name, ACCOUNTS[role]["service_account"])
        self.assertFalse(spec.automount_service_account_token)
        base = spec.containers[0]
        self.assertEqual(base.name, "base")
        self.assertNotIn("REC_POSTGRES_DSN", [e.name for e in base.env])
        env = {e.name: e.value for e in base.env if e.name.startswith("AWS_")}
        self.assertEqual(env["AWS_ROLE_ARN"], ACCOUNTS[role]["role_arn"])
        self.assertEqual(env["AWS_EC2_METADATA_DISABLED"], "true")
        self.assertEqual(
            env["AWS_WEB_IDENTITY_TOKEN_FILE"], ACCOUNTS[role]["token_file"]
        )
        token = spec.volumes[0].projected.sources[0].service_account_token
        self.assertEqual(token.audience, "sts.amazonaws.com")
        self.assertEqual(token.expiration_seconds, 3600)
        self.assertEqual(
            base.volume_mounts[0].mount_path + "/" + token.path,
            env["AWS_WEB_IDENTITY_TOKEN_FILE"],
        )

    def test_exact_training_task_roles(self):
        from scripts.airflow_identity import cloud_dag

        result = cloud_dag(TRAINING, ACCOUNTS)
        training, performance = run_overrides(result)
        expected = {"quality": "quality-read"}
        for model in ("rec_model", "conversion_model"):
            expected[model + ".prepare"] = "training-register"
            expected[model + ".register"] = "training-register"
            expected[model + ".apply"] = "model-promote"
        self.assertEqual(set(training), {*expected, "rec_model.relations"})
        for task, role in expected.items():
            cfg = training[task].executor_config
            self.assertTrue(cfg["keep"])
            self.assert_role(cfg["pod_override"], role)
        self.assertEqual(set(performance), {"forward_validated_request"})
        self.assert_role(
            performance["forward_validated_request"].executor_config["pod_override"],
            "quality-read",
        )

    def test_relations_uses_one_required_db_key_without_an_aws_role(self):
        from scripts.airflow_identity import cloud_dag

        training, _ = run_overrides(cloud_dag(TRAINING, ACCOUNTS))
        self.assertIn("rec_model.relations", set(training))
        config = training["rec_model.relations"].executor_config
        self.assertTrue(config["keep"])
        spec = config["pod_override"].spec
        self.assertFalse(getattr(spec, "service_account_name", None))
        self.assertFalse(getattr(spec, "volumes", None))
        (base,) = spec.containers
        self.assertEqual(base.name, "base")
        self.assertFalse(getattr(base, "env_from", None))
        (dsn,) = base.env
        self.assertEqual(dsn.name, "REC_POSTGRES_DSN")
        self.assertIsNone(getattr(dsn, "value", None))
        source = dsn.value_from.secret_key_ref
        self.assertEqual(source.name, "airflow-model-db")
        self.assertEqual(source.key, dsn.name)
        self.assertIs(source.optional, False)

    def test_preserves_logic_and_removes_static_overrides(self):
        from scripts.airflow_identity import cloud_dag

        result = cloud_dag(TRAINING, ACCOUNTS)
        for word in (
            "mlflow-env",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "instance-profile",
            "registration_pod",
        ):
            self.assertNotIn(word, result)
        self.assertIn("target.retry_delay = timedelta(seconds=45)", result)
        self.assertIn("checked_quality(spec)", result)
        self.assertEqual(run_overrides(result, executor="LocalExecutor"), ({}, {}))

    def test_replay_trigger_only_and_preserve_existing_overrides(self):
        from scripts.airflow_identity import cloud_replay_dag

        rendered = cloud_replay_dag(REPLAY, ACCOUNTS)
        trigger, daily = run_overrides(rendered)
        self.assert_role(trigger["pod_override"], "quality-read")
        env = trigger["pod_override"].spec.containers[0].env
        self.assertIn("REPLAY_REDIS_CLOCK_URL", [e.name for e in env])
        self.assertEqual(
            daily["pod_template_file"], "/opt/airflow/executor/daily-task.yaml"
        )
        self.assertFalse(
            any(
                e.name.startswith("AWS_")
                for e in daily["pod_override"].spec.containers[0].env
            )
        )

    def test_reject_unrecognized_base(self):
        from scripts.airflow_identity import cloud_dag, cloud_replay_dag

        for func in (cloud_dag, cloud_replay_dag):
            with self.subTest(func=func.__name__), self.assertRaises(ValueError):
                func("pass", ACCOUNTS)
