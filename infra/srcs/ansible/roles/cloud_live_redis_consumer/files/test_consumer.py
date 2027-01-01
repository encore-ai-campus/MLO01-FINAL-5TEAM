"""Cloud consumer tests with no access to a broker or cluster."""
import json
import unittest
from unittest.mock import patch

import consumer as c


RUN = "live-web-20261214"
IP = "10.0.0.7"
GROUP = RUN + "-redis-group"


class ConsumerTests(unittest.TestCase):
    def test_single_member(self):
        row = f"{GROUP} client /{IP} cli 6 {c.TOPIC}(0,1,2,3,4,5)"
        c.membership(row, GROUP, IP)
        for bad in (row + "\n" + row, row.replace(IP, "other"), row.replace("4,5", "4,4")):
            with self.assertRaises(ValueError):
                c.membership(bad, GROUP, IP)

    def test_classic_group_with_kafka_44_epochs(self):
        row = f"{GROUP} client /{IP} cli 6 - {c.TOPIC}:0,1,2,3,4,5 - -"
        c.membership(row, GROUP, IP)
        c.membership(row, GROUP, "10.10.2.11," + IP)
        with self.assertRaises(ValueError):
            c.membership(row, GROUP, "10.10.2.11,10.0.0.8")
        for bad in (row.replace(":0,1", ":1,1"), row.replace(c.TOPIC, "rec_behavior_clean"), row + " other:1"):
            with self.assertRaises(ValueError):
                c.membership(bad, GROUP, IP)

    def test_secret_and_live_settings(self):
        env = dict(RUN_ID=RUN, KAFKA_BOOTSTRAP_SERVERS="brokers", ACTION_TOPIC="rec_behavior_live",
                   REFINED_TOPIC=c.TOPIC, DATA06_REPLAY_SPEED="1", DATA06_DECISION_ID_RETENTION_SECONDS="10800",
                   DATA06_INTEREST_STORAGE_FORMAT="compressed", DATA06_USER_STATE_STORAGE_FORMAT="compressed")
        items = [dict(name=k, value=v) for k, v in env.items()]
        items.append(dict(name="DATA06_REDIS_URL", valueFrom={"secretKeyRef": {
            "name": "frontend-env", "key": "REDIS_URL"}}))
        c.environment(items, "brokers", RUN)
        for wrong in (items[:-1], items + [items[0]], items + [dict(name="DATA06_REDIS_GROUP_ID", value="vm")]):
            with self.assertRaises(ValueError):
                c.environment(wrong, "brokers", RUN)

    def test_verify_never_creates(self):
        with patch.object(c, "check_judge"), patch.object(c, "active", return_value=[]), patch.object(c, "kube") as k:
            with self.assertRaises(ValueError):
                c.deploy({}, "verify", "brokers", RUN)
            k.assert_not_called()

    def test_recheck_after_event(self):
        logs = "DATA06_LATENCY [10,11,12,13]\nDATA06_REDIS_APPLIED [[1,3,10,13]]"
        with patch.object(c, "check_judge"), patch.object(c, "active"), patch.object(c, "existing", return_value=True), \
                patch.object(c, "inspect_pod", return_value=("pod", IP)), patch.object(c, "kube", return_value=logs) as k:
            result = c.deploy({}, "verify", "brokers", RUN)
            self.assertTrue(result["applied_checked"])
            self.assertFalse(result["created"])
            self.assertEqual([call.args[0] for call in k.call_args_list], ["rollout", "exec", "logs"])

    def test_fresh_deployment(self):
        logs = "DATA06_REDIS_READY " + json.dumps({"group": GROUP, "positions": dict.fromkeys("012345", 0)})
        replies = ["", "", "job.batch/cloud-db1-ready-test", "", "", "", "", logs]
        with patch.object(c, "check_judge"), patch.object(c, "active", return_value=[]), \
                patch.object(c, "inspect_pod", return_value=("pod", IP)), patch.object(c, "kube", side_effect=replies) as k:
            result = c.deploy({"metadata": {}}, "empty", "brokers", RUN)
            self.assertTrue(result["ready_log"] and result["created"])
            self.assertEqual([call.args[0] for call in k.call_args_list],
                             ["get", "get", "create", "wait", "create", "rollout", "exec", "logs"])

    def test_group(self):
        rows = "\n".join(f"{GROUP} {c.TOPIC} {i} 3 3 0 client /{IP} cli" for i in range(6))
        self.assertEqual(c.offsets(rows, GROUP, IP), 0)
        for bad in (rows.splitlines()[0], rows.replace(IP, "other"), rows.replace(" 0 client", " - client")):
            with self.assertRaises(ValueError):
                c.offsets(bad, GROUP, IP)

    def test_start(self):
        ready = "DATA06_REDIS_READY " + json.dumps({"group": GROUP, "positions": dict.fromkeys("012345", 0)})
        self.assertTrue(c.ready(ready, GROUP))
        self.assertFalse(c.ready(ready, GROUP + "-other"))
        self.assertFalse(c.ready(ready.replace('"5": 0', '"6": 0'), GROUP))

    def test_apply(self):
        logs = "DATA06_LATENCY [10,11,12,13]\nDATA06_REDIS_APPLIED [[1,3,10,13]]"
        self.assertTrue(c.applied(logs))
        self.assertFalse(c.applied(logs.replace("10,13", "10,14")))
        self.assertFalse(c.applied("DATA06_REDIS_APPLIED []"))

    def test_new_cluster_only(self):
        with patch.object(c, "kube") as kube:
            for mode in ("verify", "populated", "unknown"):
                with self.assertRaises(ValueError):
                    c.create({}, mode, [])
            with self.assertRaises(ValueError):
                c.create({}, "empty", [{"kind": "Pod"}])
            kube.assert_not_called()

    def test_reject_replay_and_other_owners(self):
        self.assertTrue(c.is_consumer({"metadata": {"name": c.NAME}, "spec": {}}))
        self.assertFalse(c.is_consumer({"metadata": {"name": "redis-consumer"}, "spec": {}}))
        rogue = {"metadata": {"name": "another"}, "spec": {"containers": [
            {"args": ["--stage", "redis", "--live-action-clock"]}]}}
        self.assertTrue(c.is_consumer(rogue))
