"""Offline checks for the native cloud Kafka allowlist."""

import unittest
from unittest.mock import Mock

import topics


class TopicTests(unittest.TestCase):
    def test_live_state_is_independent_of_replay(self):
        specs = topics.desired("replay-1", "Live.2_A")
        self.assertEqual(specs["live-judge-Live.2_A"], (1, {"cleanup.policy": "compact", "min.insync.replicas": "2"}))
        self.assertIn("replay-1-replay-progress", specs)
        for name in ("rec_behavior_live", "rec_behavior_live_clean"):
            self.assertEqual(specs[name], (6, {"min.insync.replicas": "2", "message.timestamp.type": "LogAppendTime"}))
        for invalid in ("bad/id", "REPLACE_ME", "a" * 234):
            with self.assertRaises(ValueError):
                topics.desired("", invalid)

    def test_empty_requires_all_thirteen_watermarks(self):
        run = Mock()
        rows = [f"{name}:{i}:0" for name, count in topics.live_counts("x").items() for i in range(count)]
        run.return_value = "\n".join(rows)
        self.assertTrue(topics.empty_live(run, "x"))
        run.return_value = "\n".join(rows[:-1])
        with self.assertRaises(ValueError):
            topics.empty_live(run, "x")
        run.return_value += "\nlive-judge-x:0:1"
        self.assertFalse(topics.empty_live(run, "x"))

    def test_journal_does_not_count_as_consumer_data(self):
        rows = [f"{name}:{i}:0" for name, count in topics.live_counts("x").items() for i in range(count)]
        rows[-1] = "live-judge-x:0:3"
        run = Mock(return_value="\n".join(rows))
        self.assertEqual(topics.live_readiness(run, "x"), {"live_empty": False, "live_streams_empty": True})
        for index in (0, 6):
            run.return_value = "\n".join(rows[:index] + [rows[index][:-1]+"1"] + rows[index+1:])
            self.assertFalse(topics.live_readiness(run, "x")["live_streams_empty"])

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
