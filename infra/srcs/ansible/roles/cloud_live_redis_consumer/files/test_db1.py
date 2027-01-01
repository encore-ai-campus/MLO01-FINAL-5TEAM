"""No cluster required."""
import json
import unittest
from unittest.mock import Mock, patch

import consumer


class FirstBoot(unittest.TestCase):
    def run_probe(self, recovery, mode):
        with patch.dict("sys.modules", redis_recovery_ready=recovery), patch("sys.argv", ["-c", mode]):
            exec(consumer.DB1_SCRIPT, {})

    def test_check_is_read_only_and_rejects_stale_marker(self):
        recovery = Mock()
        client = recovery.connect_redis.return_value
        client.connection_pool.connection_kwargs = {"db": 1}
        recovery.is_ready.return_value = False
        with self.assertRaises(SystemExit):
            self.run_probe(recovery, "check")
        recovery.connect_redis.assert_called_once_with(db=1)
        recovery.is_ready.assert_called_once_with(client, replay_run_id=None)
        client.eval.assert_not_called()

    def test_no_write_on_wrong_database(self):
        recovery = Mock()
        client = recovery.connect_redis.return_value
        client.connection_pool.connection_kwargs = {"db": 0}
        with self.assertRaises(SystemExit):
            self.run_probe(recovery, "bootstrap")
        client.eval.assert_not_called()

    def test_only_empty_stream_can_start_job(self):
        for mode in ("populated", "verify"):
            with patch.object(consumer, "kube") as kube, self.assertRaises(ValueError):
                consumer.create({}, mode, [])
            kube.assert_not_called()

    def test_job_failure_prevents_deployment(self):
        replies = ["", "", "job.batch/cloud-db1-ready-test", ValueError("timeout")]
        with patch.object(consumer, "kube", side_effect=replies) as kube:
            with self.assertRaises(ValueError):
                consumer.create({"metadata": {}}, "empty", [])
        self.assertEqual(kube.call_args.args[0], "wait")
        job = json.loads(kube.call_args_list[2].kwargs["manifest"])
        spec = job["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        runner, = spec["containers"]
        self.assertEqual(runner["image"], consumer.IMAGE)
        self.assertEqual(runner["env"][0]["valueFrom"]["secretKeyRef"], {"name": "frontend-env", "key": "REDIS_URL"})

    def test_verify_checks_without_bootstrapping(self):
        with patch.object(consumer, "kube") as kube:
            consumer.check_db1("pod-x")
        self.assertEqual(kube.call_args.args[0], "exec")
        self.assertEqual(kube.call_args.args[-1], "check")
