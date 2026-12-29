"""Offline checks for the native cloud Kafka allowlist."""

import unittest
from unittest.mock import Mock

import topics


class TopicTests(unittest.TestCase):
    def test_scope(self):
        base = topics.desired("")
        self.assertEqual(len(base), 7)
        self.assertTrue(all(name.startswith("rec_") for name in base))
        self.assertEqual(topics.desired("run-1").keys() - base.keys(), {"run-1-replay-progress"})
        with self.assertRaises(ValueError):
            topics.desired("invalid.*")

    def test_wrong_cluster(self):
        run = Mock(return_value="ClusterId: vm")
        with self.assertRaisesRegex(ValueError, "cluster ID"):
            topics.check_cluster(run, "cloud", {})
        run.assert_called_once_with("metadata-quorum", "describe", "--status")

    def test_missing_read_only(self):
        run = Mock(return_value="Topic: replay-283-1218-refined")
        specs = topics.desired("")
        self.assertEqual(topics.reconcile(run, specs, [], "preflight")["missing"], sorted(specs))
        with self.assertRaisesRegex(ValueError, "Missing topics"):
            topics.reconcile(run, specs, [], "verify")
        self.assertTrue(all("--describe" in call.args for call in run.call_args_list))

    def test_drift_blocks_all_creates(self):
        run = Mock(return_value="Topic: rec_feedback PartitionCount: 3 ReplicationFactor: 3 Configs: min.insync.replicas=1")
        with self.assertRaisesRegex(ValueError, "overrides"):
            topics.reconcile(run, topics.desired(""), ["1", "2", "3"], "apply")
        run.assert_called_once_with("topics", "--describe", "--exclude-internal")

    def test_partial_isr(self):
        self.assertFalse(topics.partition_ok("Leader: 1 Replicas: 1,2,3 Isr: 1,2", ["1", "2", "3"]))


if __name__ == "__main__":
    unittest.main()
