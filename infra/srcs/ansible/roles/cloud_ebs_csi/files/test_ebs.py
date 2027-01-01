"""Offline safety and rollout tests for the native cloud EBS installation."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def account():
    return dict(namespace="kube-system", service_account="ebs-csi-controller-sa", region="ap-northeast-2",
                audience="sts.amazonaws.com", token_file="/var/run/secrets/aws/token",
                role_arn="arn:aws:iam::" + "0" * 12 + ":role/mlo430-cloud-ebs-csi-controller")


def worker(i):
    return dict(name=f"worker-{i}", instance=f"i-{i:017x}", zone="ap-northeast-2a", vpc="vpc-" + "a" * 17)


def registration(host):
    topology = "topology.ebs.csi.aws.com/zone"
    driver = dict(name="ebs.csi.aws.com", nodeID=host["instance"], topologyKeys=[topology])
    labels = {topology: host["zone"], "kubernetes.io/hostname": host["name"]}
    return {"spec": {"drivers": [driver]}}, labels


class Render(unittest.TestCase):
    def test_changed_chart_fails_before_rendering(self):
        import ebs_render

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "untrusted.tgz"
            path.write_bytes(b"wrong chart")
            with self.assertRaises(ValueError):
                ebs_render.chart(path, Path(tmp), True)

    def test_offline_contract_never_downloads_files(self):
        import ebs_render

        with tempfile.TemporaryDirectory() as tmp, patch.object(ebs_render, "urlopen") as fetch:
            with self.assertRaises(ValueError):
                ebs_render.chart(None, Path(tmp), True)
            fetch.assert_not_called()

    def test_reject_unselected_csi(self):
        import ebs_render

        with self.assertRaises(ValueError):
            ebs_render.validate_patch({}, None)

    def test_refuse_unreviewed_patch_fields(self):
        import ebs_render

        sa = account()
        doc = ebs_render.expected_patch(sa)
        doc["spec"]["template"]["spec"]["containers"][0]["image"] = "unexpected"
        with self.assertRaises(ValueError):
            ebs_render.validate_patch(doc, sa)

    def test_wrong_role_cannot_be_injected(self):
        import ebs_render

        sa = account()
        doc = ebs_render.expected_patch(sa | {"role_arn": "other"})
        with self.assertRaises(ValueError):
            ebs_render.validate_patch(doc, sa)

    def test_affinity_restricts_every_term_without_losing_chart_rules(self):
        import ebs_render

        expression = {"key": "other", "operator": "Exists"}
        terms = [{"matchExpressions": [expression]}, {}]
        pod = {"affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution":
                                           {"nodeSelectorTerms": terms}}}}
        workers = [worker(i)["name"] for i in range(4)]
        ebs_render.restrict_to_workers(pod, workers)
        self.assertIn(expression, terms[0]["matchExpressions"])
        for term in terms:
            self.assertIn(dict(key="kubernetes.io/hostname", operator="In", values=workers),
                          term["matchExpressions"])


class Cluster(unittest.TestCase):
    def test_failed_server_validation_stops_before_install(self):
        import ebs_cluster

        def node(kind, name):
            labels = {"kubernetes.io/hostname": name, "kubernetes.io/os": "linux"}
            return {"metadata": {"labels": labels}, "spec": {}}

        workers = [worker(i) for i in range(4)]
        calls = Mock(side_effect=["", 1, ValueError("admission denied")])
        with patch.object(ebs_cluster, "get", node), patch.object(ebs_cluster, "kubectl", calls):
            with self.assertRaisesRegex(ValueError, "admission denied"):
                ebs_cluster.run("apply", {}, workers)
        self.assertEqual([call.args[0] for call in calls.call_args_list], ["get", "diff", "apply"])
        self.assertIn("--dry-run=server", calls.call_args.args)
        self.assertNotIn("--force-conflicts", calls.call_args.args)

    def test_foreign_objects_block_installation(self):
        import ebs_cluster

        item = dict(kind="Deployment", metadata={"name": "ebs-csi-controller", "namespace": "kube-system",
                                                "labels": {"app.kubernetes.io/managed-by": "Helm"}})
        with self.assertRaises(ValueError):
            ebs_cluster.owned([item])

    def test_distinct_instances_same_vpc(self):
        import ebs_cluster

        workers = [worker(i) for i in range(4)]
        ebs_cluster.check_hosts(workers)
        for change in (dict(instance=workers[0]["instance"]), dict(vpc="vpc-" + "b" * 17)):
            with self.subTest(change), self.assertRaises(ValueError):
                ebs_cluster.check_hosts([*workers[:3], workers[-1] | change])

    def test_worker_zone_and_instance_must_match_registration(self):
        import ebs_cluster

        host = worker(1)
        node, labels = registration(host)
        self.assertTrue(ebs_cluster.registered(host, node, labels))
        self.assertFalse(ebs_cluster.registered(worker(2), node, labels))
        self.assertFalse(ebs_cluster.registered(host | {"zone": "ap-northeast-2b"}, node, labels))
        self.assertFalse(ebs_cluster.registered(host, {"spec": {"drivers": []}}, labels))

    def test_verify_does_not_install_a_missing_driver(self):
        import ebs_cluster

        run = Mock()
        with patch.object(ebs_cluster, "apply", run), self.assertRaises(ValueError):
            ebs_cluster.reconcile("verify", {}, True)
        run.assert_not_called()

    def test_preflight_and_repeat_do_not_write(self):
        import ebs_cluster

        with patch.object(ebs_cluster, "apply") as apply:
            self.assertFalse(ebs_cluster.reconcile("preflight", {}, True))
            self.assertFalse(ebs_cluster.reconcile("apply", {}, False))
            apply.assert_not_called()
            self.assertTrue(ebs_cluster.reconcile("apply", {}, True))
            apply.assert_called_once_with({})


class Metadata(unittest.TestCase):
    def test_imdsv2_reads_only_the_identity_and_primary_interface(self):
        import ec2_metadata

        mac = "00:01:02:03:04:05"
        responses = ["example", "{}", mac, worker(1)["vpc"]]
        with patch.object(ec2_metadata, "request", side_effect=responses) as request, \
                patch.object(ec2_metadata, "identity") as identity:
            ec2_metadata.read({"name": "worker-1"})
        first, *reads = request.call_args_list
        self.assertEqual(first.args, ("PUT", "api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "60"}))
        paths = ["dynamic/instance-identity/document", "meta-data/mac",
                 f"meta-data/network/interfaces/macs/{mac}/vpc-id"]
        self.assertEqual([call.args for call in reads],
                         [("GET", path, {"X-aws-ec2-metadata-token": "example"}) for path in paths])
        identity.assert_called_once_with({"name": "worker-1"}, {}, worker(1)["vpc"])

    def test_metadata_must_match_inventory_and_issuer(self):
        import ec2_metadata

        doc = dict(accountId="0" * 12, instanceId=worker(1)["instance"], region="ap-northeast-2",
                   availabilityZone="ap-northeast-2a", privateIp="192.0.2.1")
        args = dict(name="worker-1", address=doc["privateIp"], account=doc["accountId"], region=doc["region"])
        self.assertEqual(ec2_metadata.identity(args, doc, worker(1)["vpc"]), worker(1))
        for field in doc:
            with self.subTest(field), self.assertRaises(ValueError):
                ec2_metadata.identity(args, doc | {field: "other"}, worker(1)["vpc"])
