"""Synthetic state only. No AWS CLI, Terraform, user configuration or network."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.identity_bridge import SPARK, load_binding, validate_binding

ACCOUNT = "123456789012"
BUCKET = "fixture-shop"


def binding_outputs(
    account=ACCOUNT, bucket=BUCKET, services=("delta-loader",), scope=None
):
    """Unwrapped public stack outputs as returned by Trial.inspect."""
    domain = "d123.cloudfront.net"
    issuer = f"https://{domain}/oidc"
    context = {
        "account_id": account,
        "bucket": bucket,
        "region": "ap-northeast-2",
        "issuer": issuer,
    }
    distribution = f"arn:aws:cloudfront::{account}:distribution/E123ABC"
    scope_value = {
        "run": "run-1",
        "trial": "trial-1",
        "feedback_run": "feedback-bronze-1216",
        "feedback_checkpoint": "feedback-6ac79500",
        "serving": {},
        "fallback_versions": [],
        **(scope or {}),
    }
    accounts = {}
    for service in services:
        csi = service == "ebs-csi-controller"
        accounts[service] = {
            "region": context["region"],
            "issuer": issuer,
            "namespace": "kube-system" if csi else "default",
            "service_account": "ebs-csi-controller-sa" if csi else f"team5-{service}",
            "executor_service_account": f"team5-{service}-executor"
            if service in ("delta-loader", "spark-decision", "live-decision")
            else None,
            "audience": "sts.amazonaws.com",
            "role_arn": f"arn:aws:iam::{account}:role/mlo430-cloud-{service}",
            "token_file": "/var/run/secrets/aws/token",
        }
    return {
        "identity": {
            "binding": {**context, "scope": scope_value},
            "provider_arn": f"arn:aws:iam::{account}:oidc-provider/{domain}/oidc",
            "service_accounts": accounts,
        },
        "oidc": {
            "oidc": {
                **context,
                "distribution_id": "E123ABC",
                "distribution_arn": distribution,
                "domain": domain,
            }
        },
        "storage": {
            "data_bucket": bucket,
            "oidc_binding": {"bucket": bucket, "distribution_arn": distribution},
        },
    }


class BindingTests(unittest.TestCase):
    def test_services_and_scope(self):
        self.assertEqual(SPARK, {"delta-loader", "spark-decision", "live-decision"})
        services = sorted(SPARK) + [
            "ebs-csi-controller",
            "mlflow-artifact",
            "backend-read",
        ]
        fallback = ["pop-20191102T000000Z-r1", "pop-20191104T000000Z-r2"]
        outputs = binding_outputs(
            services=services,
            scope={"fallback_versions": fallback, "feedback_run": "feedback-custom"},
        )
        cfg = {
            "TF_VAR_identity_services": json.dumps(services[::-1] + services[:1]),
            "TF_VAR_identity_scope": json.dumps(
                {
                    "run": "run-1",
                    "trial": "trial-1",
                    "fallback_versions": fallback[::-1],
                }
            ),
        }
        accounts, scope = validate_binding(ACCOUNT, BUCKET, cfg, outputs)
        self.assertEqual(accounts, outputs["identity"]["service_accounts"])
        self.assertEqual(scope["feedback_run"], "feedback-custom")

    def test_reject_wrong_authority(self):
        for stack, key in [
            ("storage", "oidc_binding"),
            ("oidc", "oidc"),
            ("identity", "binding"),
        ]:
            for field in binding_outputs()[stack][key]:
                with (
                    self.subTest(stack=stack, field=field),
                    self.assertRaises(SystemExit),
                ):
                    outputs = binding_outputs()
                    outputs[stack][key][field] = "wrong"
                    validate_binding(ACCOUNT, BUCKET, {}, outputs)
        for stack, key in [
            ("storage", "data_bucket"),
            ("identity", "provider_arn"),
            ("identity", "service_accounts"),
        ]:
            outputs = binding_outputs()
            del outputs[stack][key]
            with self.assertRaises(SystemExit):
                validate_binding(ACCOUNT, BUCKET, {}, outputs)

    def test_reject_same_foreign_distribution_in_both_stacks(self):
        outputs = binding_outputs()
        arn = "arn:aws:cloudfront::111111111111:distribution/E123ABC"
        outputs["oidc"]["oidc"]["distribution_arn"] = arn
        outputs["storage"]["oidc_binding"]["distribution_arn"] = arn
        with self.assertRaises(SystemExit):
            validate_binding(ACCOUNT, BUCKET, {}, outputs)

    def test_reject_wrong_service_identity(self):
        for service in ("ebs-csi-controller", "spark-decision", "feedback-loader"):
            outputs = binding_outputs(services=[service])
            for field in outputs["identity"]["service_accounts"][service]:
                with (
                    self.subTest(service=service, field=field),
                    self.assertRaises(SystemExit),
                ):
                    invalid = binding_outputs(services=[service])
                    invalid["identity"]["service_accounts"][service][field] = "wrong"
                    validate_binding(ACCOUNT, BUCKET, {}, invalid)

    def test_reject_unknown_or_empty_service_selection(self):
        for services in ([], ["unknown"], ["backend-read"]):
            with self.assertRaises(SystemExit):
                validate_binding(
                    ACCOUNT, BUCKET, {}, binding_outputs(services=services)
                )

    def test_reject_requested_configuration_drift(self):
        for cfg in (
            {"TF_VAR_identity_scope": "{"},
            {"TF_VAR_identity_scope": '{"run":"old"}'},
            {"TF_VAR_identity_scope": '{"unknown":"old"}'},
            {"TF_VAR_identity_services": '["redis-rebuild"]'},
        ):
            with self.assertRaises(SystemExit):
                validate_binding(ACCOUNT, BUCKET, cfg, binding_outputs())

    def test_request_defaults_and_pinned_model_versions(self):
        serving = {"rec_model": [{"trial": "trial-1", "version": "v1"}]}
        outputs = binding_outputs(services=["backend-read"], scope={"serving": serving})
        cfg = {
            "TF_VAR_identity_scope": json.dumps(
                {"fallback_versions": None, "serving": serving}
            )
        }
        _, scope = validate_binding(ACCOUNT, BUCKET, cfg, outputs)
        self.assertEqual(scope["serving"], serving)
        with self.assertRaises(SystemExit):
            validate_binding(
                ACCOUNT, BUCKET, {"TF_VAR_identity_scope": '{"serving":{}}'}, outputs
            )

    def test_reject_unsafe_scope(self):
        for override in (
            {"trial": "../escape"},
            {"run": "current"},
            {"feedback_run": ""},
            {"serving": {"bad_model": [{"trial": "t", "version": "v"}]}},
            {"serving": {"rec_model": [{"trial": "t", "version": "*"}]}},
            {"fallback_versions": ["arbitrary"]},
        ):
            with self.assertRaises(SystemExit):
                validate_binding(ACCOUNT, BUCKET, {}, binding_outputs(scope=override))


class LocalOutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".cache")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root.joinpath("account_id").write_text(ACCOUNT, encoding="ascii")
        state = patch("scripts.local_state.ROOT", self.root)
        state.start()
        self.addCleanup(state.stop)
        for stack, outputs in binding_outputs().items():
            self.write_state(stack, outputs)

    def write_state(self, stack, outputs, managed=True):
        path = self.root / stack / "terraform.tfstate"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "version": 4,
                    "resources": [{"mode": "managed", "instances": [{}]}]
                    if managed
                    else [],
                    "outputs": {
                        k: {"sensitive": False, "value": v} for k, v in outputs.items()
                    },
                }
            ),
            encoding="utf8",
        )
        return path

    def test_read_approved_outputs(self):
        expected = validate_binding(ACCOUNT, BUCKET, {}, binding_outputs())
        self.assertEqual(load_binding(ACCOUNT, BUCKET, {}), expected)

    def test_no_identity_yet(self):
        with patch("scripts.local_state.ROOT", self.root / "fresh"):
            self.assertIsNone(load_binding(ACCOUNT, BUCKET, {}))

    def test_empty_identity_after_destroy(self):
        self.write_state("identity", {}, managed=False)
        self.assertIsNone(load_binding(ACCOUNT, BUCKET, {}))

    def test_reject_partial_or_corrupt_state(self):
        for stack in ("identity", "oidc", "storage"):
            path = self.write_state(stack, {})
            with self.assertRaises(SystemExit):
                load_binding(ACCOUNT, BUCKET, {})
            path.write_text("broken", encoding="utf8")
            with self.assertRaises(SystemExit):
                load_binding(ACCOUNT, BUCKET, {})
            self.write_state(stack, binding_outputs()[stack])

    def test_reject_lock_and_wrong_marker(self):
        with self.assertRaises(SystemExit):
            load_binding("111111111111", BUCKET, {})
        (self.root / "identity" / ".terraform.tfstate.lock.info").touch()
        with self.assertRaises(SystemExit):
            load_binding(ACCOUNT, BUCKET, {})

    def test_refuse_sensitive_output_without_disclosing_value(self):
        path = self.root / "identity" / "terraform.tfstate"
        document = json.loads(path.read_text(encoding="utf8"))
        document["outputs"]["service_accounts"] = {
            "sensitive": True,
            "value": "redact-fixture",
        }
        path.write_text(json.dumps(document), encoding="utf8")
        with self.assertRaises(SystemExit) as caught:
            load_binding(ACCOUNT, BUCKET, {})
        self.assertNotIn("redact-fixture", str(caught.exception))
