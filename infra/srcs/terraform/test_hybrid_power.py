"""Offline tests. No AWS credentials or SDK required."""

import json
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch


def enforce(*args):
    from modules.power.watchdog import enforce as run

    return run(*args)


def check_config(*args):
    from scripts.power import check_config as parse

    return parse(*args)


def check_reuse(*args):
    from scripts.power import check_reuse as verify

    return verify(*args)


ACCOUNT = "123456789012"
CONFIG = {"principal_arn": f"arn:aws:iam::{ACCOUNT}:role/airflow", "max_minutes": 90}
INSTANCE = "i-12345678901234567"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def instance(minutes, state="running"):
    return {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": INSTANCE,
                        "State": {"Name": state},
                        "LaunchTime": NOW - timedelta(minutes=minutes),
                    }
                ]
            }
        ]
    }


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.ec2 = Mock()

    def check(self, *responses):
        self.ec2.describe_instances.side_effect = responses
        return enforce(self.ec2, INSTANCE, 90, NOW)

    def test_deadline_requests_only_normal_stop(self):
        self.assertEqual(self.check(instance(90), instance(90)), "stop_requested")
        self.ec2.describe_instances.assert_called_with(InstanceIds=[INSTANCE])
        self.ec2.stop_instances.assert_called_once_with(InstanceIds=[INSTANCE])

    def test_new_session_is_spared(self):
        self.check(instance(200), instance(1))
        self.ec2.stop_instances.assert_not_called()

    def test_early_or_inactive_instances_are_skipped(self):
        self.check(instance(89))
        for state in ["stopping", "stopped", "pending", "terminated"]:
            self.check(instance(100, state))
        self.ec2.stop_instances.assert_not_called()

    def test_wrong_response_fails_closed(self):
        bad = instance(100)
        bad["Reservations"][0]["Instances"][0]["InstanceId"] = "i-other"
        with self.assertRaises(ValueError):
            self.check(bad)
        self.ec2.stop_instances.assert_not_called()

    def test_failed_stop_is_reported_and_next_tick_retries(self):
        self.ec2.stop_instances.side_effect = [RuntimeError(), {}]
        with self.assertRaises(RuntimeError):
            self.check(instance(100), instance(100))
        self.check(instance(101), instance(101))
        self.assertEqual(self.ec2.stop_instances.call_count, 2)


class ConfigTest(unittest.TestCase):
    def test_invalid_targets_blocked(self):
        for changes in [
            {"principal_arn": "*"},
            {"max_minutes": 0},
            {"max_minutes": 5.2},
            {"dedicated_bastion": "false"},
            {"principal_arn": "arn:aws:iam::999999999999:role/x"},
        ]:
            with self.assertRaises(ValueError):
                check_config(json.dumps(CONFIG | changes), ACCOUNT)

    def test_no_reuse_of_dedicated_jump_for_cloud(self):
        with self.assertRaises(ValueError):
            check_reuse("cloud", {}, {"bastion": {"power_control": CONFIG}}, False)

    def test_mismatch_requires_review(self):
        with self.assertRaises(ValueError):
            check_reuse("hybrid", CONFIG, {"hybrid": {"instances": {}}}, False)

    def test_shared_jump_is_not_an_airflow_target(self):
        check_reuse(
            "hybrid",
            CONFIG,
            {"bastion": {"bastion": {}}, "hybrid": {"power_control": CONFIG}},
            False,
        )

    def test_cloud_blocks_dedicated_bastion_creation(self):
        from scripts.power import prepare

        with (
            patch("scripts.power.active", return_value=True),
            self.assertRaises(ValueError),
        ):
            prepare("bastion", CONFIG | {"dedicated_bastion": True})

    def test_existing_dedicated_bastion_blocks_cloud_apply(self):
        from scripts.power import prepare

        with (
            patch("scripts.power.managed", return_value=[{}]),
            self.assertRaises(ValueError),
        ):
            prepare("cloud", {})

    def test_deterministic_package_contains_only_handler(self):
        from scripts.power import build_zip

        with (
            tempfile.TemporaryDirectory(dir=".cache") as tmp,
            patch("scripts.power.safe", return_value=Path(tmp)),
        ):
            build_zip()
            path = Path(tmp) / "watchdog.zip"
            original = path.read_bytes()
            build_zip()
            self.assertEqual(original, path.read_bytes())
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), ["watchdog.py"])
                self.assertEqual(
                    archive.read("watchdog.py"),
                    Path("modules/power/watchdog.py").read_bytes(),
                )

    def test_dedicated_requires_bastion(self):
        with self.assertRaises(ValueError):
            check_reuse("hybrid", CONFIG | {"dedicated_bastion": True}, {}, True)
