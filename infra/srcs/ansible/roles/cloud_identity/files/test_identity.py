"""Offline tests for the #430 public contract. No AWS profile or kubeconfig."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def context():
    domain = "d432example.cloudfront.net"
    return dict(account_id="0" * 12, bucket="example-data", region="ap-northeast-2",
                issuer=f"https://{domain}/oidc", domain=domain)


def account(key):
    ctx = context()
    csi = key == "ebs-csi-controller"
    return dict(
        namespace="kube-system" if csi else "default",
        service_account="ebs-csi-controller-sa" if csi else f"team5-{key}",
        executor_service_account=f"team5-{key}-executor" if key == "delta-loader" else None,
        issuer=ctx["issuer"], region=ctx["region"], audience="sts.amazonaws.com",
        token_file="/var/run/secrets/aws/token",
        role_arn=f"arn:aws:iam::{ctx['account_id']}:role/mlo430-cloud-{key}",
    )


def outputs(key="quality-read"):
    ctx = context()
    return {
        "binding": {"value": {k: ctx[k] for k in ("account_id", "bucket", "region", "issuer")}},
        "provider_arn": {"value": f"arn:aws:iam::{ctx['account_id']}:oidc-provider/{ctx['domain']}/oidc"},
        "service_accounts": {"value": {key: account(key)}},
    }


def sa(name="team5-quality-read", api=False):
    return dict(apiVersion="v1", kind="ServiceAccount", metadata=dict(name=name, namespace="default"),
                automountServiceAccountToken=api)


class Contract(unittest.TestCase):
    def test_live_kafka_has_no_spark_identity(self):
        import binding

        self.assertEqual(binding.SPARK, {"delta-loader", "spark-decision"})
        self.assertNotIn("live-decision", binding.SUPPORTED)
        with self.assertRaises(ValueError):
            binding.accounts(outputs("live-decision"), context())
        self.assertNotIn("live-decision", str(binding.guard()))

    def test_reject_cross_environment(self):
        import binding

        for field in ("account_id", "bucket", "region", "issuer"):
            with self.subTest(field), self.assertRaises(ValueError):
                binding.accounts(outputs(), context() | {field: "other"})

    def test_reject_unknown_provider_or_sensitive_output(self):
        import binding

        for override in ({"value": "other"}, {"sensitive": True}):
            data = outputs()
            data["provider_arn"].update(override)
            with self.assertRaises(ValueError):
                binding.accounts(data, context())

    def test_reject_changed_role_subject_or_audience(self):
        import binding

        for field in account("delta-loader"):
            data = outputs("delta-loader")
            data["service_accounts"]["value"]["delta-loader"][field] = "other"
            with self.subTest(field), self.assertRaises(ValueError):
                binding.accounts(data, context())

    def test_reject_unapproved_service(self):
        import binding

        with self.assertRaises(ValueError):
            binding.accounts(outputs("unknown"), context())

    def test_reject_foreign_manifest_and_wrong_automount(self):
        import binding

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "service-accounts.yaml"
            for doc in (sa(api=True), sa("default"), sa() | {"kind": "Secret"},
                        sa() | {"imagePullSecrets": [{"name": "other"}]}):
                path.write_text(json.dumps(doc), encoding="utf8")
                with self.subTest(doc["kind"]), self.assertRaises(ValueError):
                    binding.plan(outputs(), context(), Path(root))

    def test_optional_airflow_role_without_workloads(self):
        import binding

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "service-accounts.yaml"
            path.write_text(json.dumps(sa()), encoding="utf8")
            result = binding.plan(outputs(), context(), Path(root))
            self.assertEqual([o["kind"] for o in result["objects"]], ["ServiceAccount"])
            self.assertEqual(len(result["checks"]), 1)
            self.assertIsNone(result["csi"])

    def test_driver_rbac_is_namespaced_and_excludes_executors(self):
        import binding

        docs = binding.resources(binding.accounts(outputs("delta-loader"), context()))
        drivers = [o for o in docs if o["kind"] == "RoleBinding"]
        self.assertEqual(len(drivers), 1)
        self.assertEqual(drivers[0]["subjects"], [
            {"kind": "ServiceAccount", "name": "team5-delta-loader", "namespace": "default"}
        ])
        self.assertEqual(drivers[0]["roleRef"]["kind"], "Role")
        self.assertEqual(next(o for o in docs if o["kind"] == "Role")["rules"][0]["resources"], ["pods"])

    def test_csi_owned_by_chart(self):
        import binding

        self.assertEqual(binding.resources(binding.accounts(outputs("ebs-csi-controller"), context())), [])


def rendered_pod(sa):
    projection = dict(path="token", expirationSeconds=3600, audience=sa["audience"])
    volume = dict(name="aws-web-identity", projected={"sources": [{"serviceAccountToken": projection}]})
    mount = dict(name=volume["name"], mountPath="/var/run/secrets/aws", readOnly=True)
    env = dict(AWS_ROLE_ARN=sa["role_arn"], AWS_WEB_IDENTITY_TOKEN_FILE=sa["token_file"],
               AWS_REGION=sa["region"], AWS_DEFAULT_REGION=sa["region"],
               AWS_STS_REGIONAL_ENDPOINTS="regional", AWS_EC2_METADATA_DISABLED="true")
    container = dict(name="ebs-plugin", env=[dict(name=k, value=v) for k, v in env.items()], volumeMounts=[mount])
    return dict(serviceAccountName=sa["service_account"], automountServiceAccountToken=True,
                volumes=[volume], containers=[container])


class Workloads(unittest.TestCase):
    def test_chart_patch_is_validated_but_never_deployed(self):
        import binding

        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "patches"
            directory.mkdir()
            name = "ebs-csi-controller"
            pod = rendered_pod(account(name))
            doc = dict(kind="Deployment", apiVersion="apps/v1", metadata=dict(name=name, namespace="kube-system"),
                       spec=dict(template=dict(spec=pod)))
            (directory / (name + ".patch.yaml")).write_text(json.dumps(doc), encoding="utf8")
            result = binding.plan(outputs(name), context(), Path(root))
            self.assertEqual(result["objects"], [])
            self.assertEqual(result["checks"], [])
            self.assertEqual(result["csi"], account(name))

    def test_reject_mismatched_container_role(self):
        import workloads

        pod = rendered_pod(account("delta-loader"))
        pod["containers"][0]["env"][0]["value"] = account("quality-read")["role_arn"]
        with self.assertRaises(ValueError):
            workloads.pod(pod, account("delta-loader"), api=True)

    def test_reject_wrong_projection_and_writable_token(self):
        import workloads

        sa = account("delta-loader")
        pod = rendered_pod(sa)
        pod["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"]["audience"] = "other"
        with self.assertRaises(ValueError):
            workloads.pod(pod, sa, api=True)
        pod = rendered_pod(sa)
        pod["containers"][0]["volumeMounts"][0]["readOnly"] = False
        with self.assertRaises(ValueError):
            workloads.pod(pod, sa, api=True)

    def test_reject_executor_using_driver_account(self):
        import workloads

        sa = account("delta-loader")
        pod = rendered_pod(sa)
        pod["automountServiceAccountToken"] = False
        with self.assertRaises(ValueError):
            workloads.pod(pod, sa, executor=True)


class LiveChecks(unittest.TestCase):
    def test_existing_objects_unchanged_and_extra_permissions_rejected(self):
        import binding
        import cluster

        objects = binding.resources(binding.accounts(outputs("delta-loader"), context()))
        with patch.object(cluster, "read", side_effect=objects), patch.object(cluster, "create") as create:
            self.assertFalse(cluster.reconcile(objects, "apply"))
            create.assert_not_called()
        role = next(obj for obj in objects if obj["kind"] == "Role")
        self.assertFalse(cluster.matches(role | {"rules": role["rules"] + [{"verbs": ["*"]}]}, role))

    def test_foreign_object_stops_batch_before_first_create(self):
        import cluster

        desired = [sa(), sa("team5-other")]
        with patch.object(cluster, "read", side_effect=[None, sa("team5-other")]), \
                patch.object(cluster, "create") as create, self.assertRaises(ValueError):
            cluster.reconcile(desired, "apply")
        create.assert_not_called()

    def test_verify_does_not_create_missing_objects(self):
        import cluster

        with patch.object(cluster, "read", return_value=None), \
                patch.object(cluster, "create") as create, self.assertRaises(ValueError):
            cluster.reconcile([sa()], "verify")
        create.assert_not_called()

    def test_preflight_makes_no_changes(self):
        import cluster

        with patch.object(cluster, "read", return_value=None), patch.object(cluster, "create") as create:
            self.assertFalse(cluster.reconcile([sa()], "preflight"))
        create.assert_not_called()

    def test_sts_response_must_match_role_subject_and_audience(self):
        import cluster

        check = account("quality-read")
        subject = "system:serviceaccount:default:team5-quality-read"
        arn = check["role_arn"].replace(":iam:", ":sts:").replace(":role/", ":assumed-role/")
        reply = (
            '<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            '<AssumeRoleWithWebIdentityResult><AssumedRoleUser>'
            f'<Arn>{arn}/team5-identity-check</Arn></AssumedRoleUser>'
            f'<SubjectFromWebIdentityToken>{subject}</SubjectFromWebIdentityToken>'
            '<Audience>sts.amazonaws.com</Audience></AssumeRoleWithWebIdentityResult>'
            '</AssumeRoleWithWebIdentityResponse>'
        )
        cluster.check_result(check, reply)
        for target in (subject, arn, "sts.amazonaws.com</Audience>"):
            with self.subTest(target), self.assertRaises(ValueError):
                cluster.check_result(check, reply.replace(target, "other</Audience>" if target.endswith(">") else "other"))

    def test_sts_denial_does_not_log_response(self):
        import cluster

        connection = Mock()
        connection.getresponse.return_value.status = 403
        connection.getresponse.return_value.read.return_value = b"private test detail"
        with patch.object(cluster, "HTTPSConnection", return_value=connection), \
                self.assertRaises(ValueError) as raised:
            cluster.exchange(account("quality-read"), "synthetic")
        self.assertNotIn("private test detail", str(raised.exception))
        self.assertEqual(connection.request.call_args.args[:2], ("POST", "/"))
