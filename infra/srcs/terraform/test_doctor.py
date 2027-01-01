import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.doctor import Doctor, QueryError, aws, settings, used_vcpus


class Tests(unittest.TestCase):
    def setUp(self):
        self.out = redirect_stdout(StringIO())
        self.out.__enter__()
        self.addCleanup(self.out.__exit__, None, None, None)
        self.d = Doctor(
            "cloud",
            {
                "AWS_PROFILE": "sample",
                "TF_VAR_account_id": "123456789012",
                "TF_VAR_data_bucket": "example-bucket",
            },
        )
        self.d.query = Mock()

    def test_read_only(self):
        with self.assertRaises(ValueError):
            aws("sample", "ec2", "run-instances")

    def test_settings(self):
        with (
            patch.object(Path, "is_file", return_value=True),
            patch.object(
                Path,
                "read_text",
                return_value="AWS_PROFILE=$(false)\nCLOUD_FRONTEND_IMAGE=fixture\nCLOUD_LIVE_RUN_ID=live-1\nTF_VAR_az=REPLACE_VALUE\nTF_VAR_key_name=test\nAWS_SECRET_ACCESS_KEY=unused",
            ),
        ):
            self.assertEqual(
                settings(Path(".env"), {"TF_VAR_key_name": "explicit"}),
                {
                    "AWS_PROFILE": "$(false)",
                    "TF_VAR_key_name": "explicit",
                    "CLOUD_FRONTEND_IMAGE": "fixture",
                    "CLOUD_LIVE_RUN_ID": "live-1",
                },
            )

    def test_stop(self):
        self.d.tools = Mock()
        self.d.query.return_value = {"Account": "000000000000"}
        self.d.run()
        self.d.query.assert_called_once_with("sts", "get-caller-identity")
        self.assertEqual(self.d.exit_code(), 1)

    def test_forbidden(self):
        self.d.query.side_effect = [
            QueryError("403"),
            {"Buckets": [{"Name": "example-bucket"}]},
        ]
        self.d.bucket()
        self.assertEqual(self.d.exit_code(), 2)

    def test_missing(self):
        self.d.query.side_effect = QueryError("404")
        self.d.bucket()
        self.assertEqual(self.d.exit_code(), 1)

    def test_backup_absent_before_first_setup(self):
        self.d.query.side_effect = QueryError("404")
        with patch("scripts.local_state.state_file") as state:
            state.return_value.exists.return_value = False
            self.d.backup_bucket()
        self.assertIn("team5-shop-cloud-pgbackrest", self.d.query.call_args.args)
        self.assertEqual(self.d.counts["WARN"], 1)
        self.assertEqual(self.d.exit_code(), 0)

    def test_backup_absent_after_setup_is_failure(self):
        self.d.query.side_effect = QueryError("404")
        with patch("scripts.local_state.state_file") as state:
            state.return_value.read_bytes.return_value = b'{"outputs":{"pgbackrest":{"value":{"bucket":"team5-shop-cloud-pgbackrest","region":"ap-northeast-2"}}}}'
            self.d.backup_bucket()
        self.d.query.assert_called_once()
        self.assertEqual(self.d.exit_code(), 1)

    def test_unmanaged_backup_rejected(self):
        self.d.query.side_effect = [{}, {"LocationConstraint": "ap-northeast-2"}]
        with patch("scripts.local_state.state_file") as state:
            state.return_value.exists.return_value = False
            self.d.backup_bucket()
        self.assertEqual(self.d.exit_code(), 1)

    def test_fresh_hybrid_no_s3(self):
        d = Doctor("hybrid", self.d.cfg, no_bastion=True)
        d.cfg["TF_VAR_az"] = "ap-northeast-2a"
        d.cfg.update(
            TF_VAR_vpc_cidr="10.30.0.0/16",
            TF_VAR_key_name="fixture",
            TF_VAR_ami_id="ami-12345678",
        )
        d.tools = Mock()
        d.query = Mock(
            side_effect=[
                {"Account": d.account, "Arn": f"arn:aws:iam::{d.account}:user/fixture"},
                {"AvailabilityZones": [{"State": "available"}]},
                {"Vpcs": []},
                {"Addresses": []},
                {"Quota": {"Value": 5}},
                {"KeyPairs": [{"KeyName": "fixture"}]},
                {"Images": [{"ImageId": "ami-12345678"}]},
                {"InstanceTypeOfferings": [{"InstanceType": "m5a.xlarge"}]},
                {"Quota": {"Value": 4}},
                {"Reservations": []},
                {"CapacityReservations": []},
                {
                    "InstanceTypes": [
                        {"InstanceType": "m5a.xlarge", "VCpuInfo": {"DefaultVCpus": 4}}
                    ]
                },
                {
                    "EvaluationResults": [
                        {
                            "EvalActionName": "ec2:RunInstances",
                            "EvalDecision": "allowed",
                        }
                    ]
                },
            ]
        )
        with (
            patch("scripts.local_state.ensure_account") as account,
            patch("scripts.local_state.active", return_value=False),
        ):
            d.run()
            account.assert_called_once_with(d.account)
        self.assertEqual(d.exit_code(), 0)
        self.assertFalse(d.counts["WARN"])
        log = self.out._new_target.getvalue()
        self.assertIn("states/hybrid/terraform.tfstate", log)
        self.assertIn("up --mode hybrid", log)
        self.assertNotIn("TF_VAR_admin_cidr", log)
        self.assertEqual(
            {call.args[0] for call in d.query.call_args_list},
            {"sts", "ec2", "service-quotas", "iam"},
        )
        actions = d.query.call_args.args
        self.assertIn("ec2:CreateVpc", actions)
        self.assertIn("ec2:RunInstances", actions)
        self.assertFalse(any(action.startswith("s3:") for action in actions))

    def test_invalid_local_state_stops_after_sts(self):
        self.d.tools = Mock()
        self.d.query.return_value = {"Account": self.d.account}
        with patch(
            "scripts.local_state.ensure_account",
            side_effect=SystemExit("internal details"),
        ):
            self.d.run()
        self.d.query.assert_called_once_with("sts", "get-caller-identity")
        self.assertEqual(self.d.exit_code(), 1)
        self.assertNotIn("internal details", self.out._new_target.getvalue())

    def test_missing_network_with_existing_compute(self):
        with (
            patch("scripts.local_state.ensure_account"),
            patch(
                "scripts.local_state.active", side_effect=lambda stack: stack == "cloud"
            ),
        ):
            self.assertFalse(self.d.local_state())
        self.assertEqual(self.d.exit_code(), 1)

    def test_identity_needs_local_issuer(self):
        self.d.mode = "identity"
        with (
            patch("scripts.local_state.ensure_account"),
            patch(
                "scripts.local_state.active",
                side_effect=lambda stack: stack == "storage",
            ),
        ):
            self.assertFalse(self.d.local_state())
        self.assertIn("Missing local oidc state", self.out._new_target.getvalue())

    def test_cpu(self):
        instance = {
            "InstanceType": "m5a.large",
            "CpuOptions": {"CoreCount": 1, "ThreadsPerCore": 2},
        }
        self.assertEqual(
            used_vcpus(
                [
                    {
                        "Instances": [
                            instance,
                            dict(instance, InstanceLifecycle="spot"),
                            dict(instance, InstanceType="g5.xlarge"),
                        ]
                    }
                ]
            ),
            2,
        )

    def test_cloud(self):
        self.d.query.side_effect = [
            {"Quota": {"Value": 32}},
            {"Reservations": []},
            {"CapacityReservations": []},
            {
                "InstanceTypes": [
                    {"InstanceType": k, "VCpuInfo": {"DefaultVCpus": v}}
                    for k, v in {
                        "m5a.large": 2,
                        "c5a.xlarge": 4,
                        "m5a.xlarge": 4,
                        "t3.small": 2,
                        "r5a.large": 2,
                    }.items()
                ]
            },
        ]
        self.d.capacity()
        self.assertIn("new cloud=32 (11 EC2)", self.out._new_target.getvalue())
        self.assertEqual(self.d.counts["WARN"], 1)

    def test_bastion(self):
        self.d.mode = "bastion"
        self.d.cfg["TF_VAR_admin_cidr"] = "10.0.0.1/32"
        self.d.admin()
        self.assertEqual(self.d.exit_code(), 1)

    def test_small_cloud_capacity(self):
        from scripts.doctor import main

        with (
            patch("sys.argv", ["doctor", "--mode", "cloud", "--size", "small"]),
            patch("scripts.doctor.settings", return_value=self.d.cfg),
            patch("scripts.doctor.Doctor.run", autospec=True) as run,
        ):
            self.assertEqual(main(), 0)
            self.d.cfg = run.call_args.args[0].cfg
        self.d.query.side_effect = [
            {"Quota": {"Value": 24}},
            {"Reservations": []},
            {"CapacityReservations": []},
            {
                "InstanceTypes": [
                    {"InstanceType": k, "VCpuInfo": {"DefaultVCpus": 2}}
                    for k in ("t3a.medium", "t3a.small")
                ]
            },
        ]
        self.d.capacity()
        output = self.out._new_target.getvalue()
        self.assertIn("new cloud=22 (11 EC2)", output)
        self.assertIn("with new t3a.micro bastion: 24 vCPU", output)

    def test_small_rejected_in_hybrid_before_aws(self):
        from scripts.doctor import main

        with (
            patch("sys.argv", ["doctor", "--mode", "hybrid", "--size", "small"]),
            patch("scripts.doctor.settings", return_value={}),
            patch("scripts.doctor.Doctor.run") as run,
            self.assertRaisesRegex(SystemExit, "requires Cloud"),
        ):
            main()
        run.assert_not_called()
