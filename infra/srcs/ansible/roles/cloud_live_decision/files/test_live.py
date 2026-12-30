"""Offline checks for the cloud-only Python worker."""

import unittest

import live


class LiveTests(unittest.TestCase):
    def test_handoff_and_rerun(self):
        for empty in [False, True]:
            self.assertFalse(live.should_create(True, empty, False))
        self.assertTrue(live.should_create(False, True, False))
        with self.assertRaisesRegex(ValueError, "handoff"):
            live.should_create(False, False, False)
        with self.assertRaises(ValueError):
            live.should_create(False, True, True)

    def test_old_spark_and_executor(self):
        for name in ("live-spark-decision", "live-spark-decision-executor"):
            with self.assertRaises(ValueError):
                live.check_legacy([{"kind": "Pod", "metadata": {"labels": {"app": name}}}])
        deployment = {"kind": "Deployment", "metadata": {"name": "live-spark-decision"}, "spec": {"replicas": 1}}
        with self.assertRaises(ValueError):
            live.check_legacy([deployment])
        deployment["spec"]["replicas"] = 0
        live.check_legacy([deployment, {"kind": "Pod", "metadata": {"labels": {"app": "delta-loader"}}}])

    def test_ready_before_events(self):
        self.assertTrue(live.evidence("LIVE_READY 0 {}", False))
        self.assertFalse(live.evidence("LIVE_READY 0 {}", True))
        self.assertFalse(live.evidence("LIVE_COMMITTED 1 0 0 ok 1\nLIVE_READY 1 {}", True))
        self.assertTrue(live.evidence("LIVE_READY 0 {}\nLIVE_COMMITTED 1 0 0 ok 1", True))

    def test_environment(self):
        values = {"RUN_ID": "Prod.1", "ACTION_TOPIC": "rec_behavior_live",
                  "REFINED_TOPIC": "rec_behavior_live_clean", "LIVE_STATE_TOPIC": "live-judge-$(RUN_ID)",
                  "DATA06_DECISION_ID_RETENTION_SECONDS": "10800", "KAFKA_BOOTSTRAP_SERVERS": "a,b,c"}
        items = [dict(name=k, value=v) for k, v in values.items()]
        self.assertEqual(live.environment(items, "a,b,c"), "Prod.1")
        for wrong in (items[::-1], items + items, items[:-1]):
            with self.assertRaises(ValueError):
                live.environment(wrong, "a,b,c")
        with self.assertRaises(ValueError):
            live.environment(items, "a,b,d")
