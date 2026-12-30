"""No credentials, live Terraform state or real AWS CLI in these tests."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ACCOUNT = "123456789012"
INSTANCE = "i-0123456789abcdef0"
ROOT = "vol-0123456789abcdef0"
CSI = "vol-0123456789abcdef1"
PVC = "pvc-01234567-89ab-cdef-0123-456789abcdef"


def disk(volume, attached=True):
    return {
        "VolumeId": volume,
        "State": "in-use" if attached else "available",
        "CreateTime": "2026-01-01T00:00:00+00:00",
        "Attachments": [{"InstanceId": INSTANCE, "DeleteOnTermination": False}]
        if attached
        else [],
        "Tags": [
            {"Key": "CSIVolumeName", "Value": PVC},
            {"Key": "ebs.csi.aws.com/cluster", "Value": "true"},
        ]
        if volume == CSI
        else [],
    }


def node():
    return {
        "id": INSTANCE,
        "tags_all": {"Project": "mlo430", "Mode": "cloud", "Role": "workers"},
        "root_block_device": [{"volume_id": ROOT}],
    }


class Contract(unittest.TestCase):
    def test_both_root_devices_survive_instance_termination(self):
        for module in ("bastion", "compute"):
            source = Path("modules", module, "main.tf").read_text(encoding="utf8")
            self.assertRegex(source, r"delete_on_termination\s*=\s*false")

    def test_normal_configs_still_protect_long_lived_stacks(self):
        for stack in ("identity", "oidc", "storage"):
            self.assertIn(
                "prevent_destroy = true",
                Path("environments", stack, "main.tf").read_text(encoding="utf8"),
            )

    def test_explicit_teardown_respects_consumers(self):
        from scripts.retire import targets

        for mode, consumer in (
            ("identity", "cloud"),
            ("oidc", "identity"),
            ("storage", "oidc"),
            ("storage", "cloud"),
        ):
            with self.subTest(mode=mode), self.assertRaises(SystemExit):
                targets(mode, {mode, consumer})

    def test_single_modes_never_cascade(self):
        from scripts.retire import targets

        self.assertEqual(
            targets("identity", {"identity", "storage", "oidc"}), ["identity"]
        )
        self.assertEqual(targets("oidc", {"oidc", "storage"}), ["oidc"])
        self.assertEqual(targets("storage", {"storage", "hybrid"}), ["storage"])
        self.assertEqual(targets("ebs", {"storage", "cloud"}), ["ebs"])

    def test_all_has_a_fixed_order(self):
        from scripts.retire import targets
        from scripts.local_state import STACKS

        self.assertEqual(
            targets("all", set(STACKS)),
            [
                "cloud",
                "hybrid",
                "bastion",
                "network",
                "ebs",
                "identity",
                "oidc",
                "storage",
            ],
        )


class Isolated(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".cache")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        Path("states").mkdir()
        Path("states/account_id").write_text(ACCOUNT)
        self.env = {
            "AWS_PROFILE": "fixture",
            "TF_VAR_account_id": ACCOUNT,
            "TF_VAR_data_bucket": "fixture-shop",
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch("builtins.print"))
        self.enterContext(
            patch("subprocess.run", side_effect=AssertionError("real CLI"))
        )


class DiskTests(Isolated):
    def setUp(self):
        super().setUp()
        from scripts import ebs

        self.ebs = ebs
        self.aws = self.enterContext(patch.object(ebs, "ec2"))
        self.live = [disk(ROOT), disk(CSI), disk("vol-0123456789abcdef2")]
        self.aws.return_value = {"Volumes": self.live}

    def remember(self):
        self.ebs.remember("cloud", [node()])

    def test_capture_root_and_attached_csi_but_not_foreign_disks(self):
        self.remember()
        self.assertEqual(set(self.ebs.records()), {ROOT, CSI})
        self.assertEqual(self.aws.call_count, 1)
        self.assertEqual(self.aws.call_args.args[0], "describe-volumes")

    def test_existing_auto_delete_mapping_blocks_termination(self):
        self.live[0]["Attachments"][0]["DeleteOnTermination"] = True
        with self.assertRaises(SystemExit):
            self.remember()
        self.assertEqual(self.ebs.records(), {})

    def test_unverifiable_root_aborts(self):
        self.live.pop(0)
        with self.assertRaises(SystemExit):
            self.remember()

    def test_refuse_reused_volume(self):
        self.remember()
        self.aws.return_value = {"Volumes": [disk(ROOT)]}
        with self.assertRaises(SystemExit):
            self.ebs.purge({ROOT}, False)
        self.assertIn(ROOT, self.ebs.records())
        self.assertNotIn("delete-volume", [c.args[0] for c in self.aws.call_args_list])

    def test_cancel_keeps_disks_and_ledger(self):
        self.remember()
        self.aws.return_value = {"Volumes": [disk(ROOT, False)]}
        with patch("builtins.input", return_value="no"), self.assertRaises(SystemExit):
            self.ebs.purge({ROOT}, False)
        self.assertIn(ROOT, self.ebs.records())
        self.assertNotIn("delete-volume", [c.args[0] for c in self.aws.call_args_list])

    def test_one_confirmed_detached_volume_leaves_others(self):
        self.remember()
        deleted = []

        def respond(action, *args):
            if action == "delete-volume":
                deleted.append(args[-1])
            return {"Volumes": [] if deleted else [disk(ROOT, False)]}

        self.aws.side_effect = respond
        with patch("builtins.input", return_value="delete-ebs-1"):
            self.ebs.purge({ROOT}, False)
        self.assertEqual(deleted, [ROOT])
        self.assertEqual(set(self.ebs.records()), {CSI})

    def test_recheck_after_confirmation_rejects_changed_identity(self):
        self.remember()
        self.aws.side_effect = [
            {"Volumes": [disk(ROOT, False)]},
            {"Volumes": [{**disk(ROOT, False), "CreateTime": "later"}]},
        ]
        with (
            patch("builtins.input", return_value="delete-ebs-1"),
            self.assertRaises(SystemExit),
        ):
            self.ebs.purge({ROOT}, False)
        self.assertIn(ROOT, self.ebs.records())
        self.assertNotIn("delete-volume", [c.args[0] for c in self.aws.call_args_list])

    def test_failure_after_first_delete_keeps_remaining_ids_for_retry(self):
        from scripts.doctor import QueryError

        self.remember()
        self.aws.side_effect = [
            {"Volumes": [disk(ROOT, False)]},
            {"Volumes": [disk(CSI, False)]},
            {"Volumes": [disk(ROOT, False)]},
            {},
            {"Volumes": []},
            {"Volumes": [disk(CSI, False)]},
            QueryError("AccessDenied"),
        ]
        with (
            patch("builtins.input", return_value="delete-ebs-2"),
            self.assertRaises(QueryError),
        ):
            self.ebs.purge({ROOT, CSI}, False)
        self.assertEqual(set(self.ebs.records()), {CSI})


class Safeguards(Isolated):
    def test_sts_mismatch_stops_before_review(self):
        from scripts import retire

        with (
            patch.object(retire, "aws", return_value={"Account": "000000000000"}),
            self.assertRaises(SystemExit),
        ):
            retire.execute("all", False)

    def test_unknown_standalone_changes_cannot_be_retired_as_oidc(self):
        from scripts.retire_stack import check_plan

        change = {
            "name": "issuer",
            "type": "aws_cloudfront_distribution",
            "change": {"actions": ["delete"]},
        }
        for extra in (
            {"name": "other"},
            {"module_address": "module.edge"},
            {"change": {"actions": ["delete", "create"]}},
        ):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                check_plan(
                    {"resource_changes": [{**change, **extra}]}, "oidc", "destroy"
                )

    def test_storage_prep_cannot_create_buckets_or_rename_them(self):
        from scripts.retire_stack import check_plan

        for action in ("update", "create", "delete"):
            change = {
                "actions": [action],
                "before": {"bucket": "old", "force_destroy": False},
                "after": {"bucket": "other", "force_destroy": True},
            }
            item = {"name": "this", "type": "aws_s3_bucket", "change": change}
            with self.subTest(action=action), self.assertRaises(SystemExit):
                check_plan({"resource_changes": [item]}, "storage", "enable-purge")

    def test_cloud_all_excludes_standalone_bastion_and_shared_network(self):
        from scripts.retire import _selection

        live = {"cloud": "a", "network": "b", "bastion": "c"}
        owners = dict.fromkeys(["cloud", "network"], Path("cloud.json"))
        self.assertEqual(_selection("cloud-all", live, owners), ["cloud", "ebs"])

    def test_stale_trial_blocks_full_teardown(self):
        from scripts.retire import _owners

        Path("states/trials").mkdir()
        Path("states/trials/cloud.json").write_text('{"cloud":"stale"}')
        with self.assertRaises(SystemExit):
            _owners({"cloud": "current"})
