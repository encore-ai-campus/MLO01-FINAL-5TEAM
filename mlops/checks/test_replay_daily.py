"""Test #286 receipts, the real producer's resume protocol and the restricted SSH entry point."""
import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from mlops import replay_daily
from mlops.checks.test_replay_automation import ReplayCase
from mlops.deploy.airflow import day_close_ssh
from reco.replay_boundaries import record_boundary
from reco.replay_resume import RemoteBatchResume, boundary_context, canonical, timestamp


class DayTests(ReplayCase):
    def setUp(self):
        super().setUp()
        self.at = "2019-11-02T00:00:00Z"
        self.day = "2019-11-01"
        self.ctx = boundary_context(self.run, self.at, "behavior", {"0": 42})
        record_boundary(self.client, self.ctx, kind="day_boundary")
        self.move(self.at, "waiting_daily_batch")
        self.client.hset(f"rec:clock:{self.run}", mapping={
            **self.ctx, "status": "waiting_daily_batch", "behavior_end_offsets": '{"0":42}'})
        self.client.hset(f"rec:replay:resume_checkpoint:{self.run}", mapping={
            "state": "waiting", "boundary": canonical(self.ctx)})
        self.ssh = self.enterContext(patch.object(replay_daily, "_ssh"))
        self.notify = self.enterContext(patch.object(replay_daily, "notify_failure"))
        self.silver = f"s3a://fixture/silver/{self.run}/silver_behavior"
        self.ssh.return_value = dict(job="day-close", status="complete", day=self.day, run_id=self.run,
                                     boundary_id=self.ctx["boundary_id"], attempt=1, silver=self.silver)
        self.s3 = Mock()
        self.publish()
        self.signal_key = f"rec:replay:resume:{self.run}"

    def publish(self, **changes):
        report = dict(run_id=self.run, attempt=1, utc_day=self.day, input=self.silver, delta_version=0,
                      downstream_allowed=True, check_rows=[{"result": "pass"}])
        body = canonical({**report, **changes}).encode()
        digest = hashlib.sha256(body).hexdigest()
        self.s3.get_object.side_effect = lambda **kwargs: {"Body": BytesIO(body)}
        root = f"day-close/{self.run}/{self.day}/r1"
        self.manifest = dict(replay_run_id=self.run, days={self.day: dict(
            delta_version=0, interest=f"s3a://fixture/{root}/interest/abc", fallback_sha256="a" * 64,
            quality=dict(key=f"{root}/quality-{digest}.json", sha256=digest))},
            versions=[dict(data_cutoff_at=self.at, list_version="v1", sha256="a" * 64,
                           key=f"fallback/{self.run}/v1/popular.json")])
        self.client.set(f"rec:day-close:{self.run}:manifest", canonical(self.manifest))

    def poll(self):
        replay_daily.poll_daily(self.client, self.schedule, self.s3, "airflow-local")

    def test_complete_replays_signal_once_even_if_reply_lost(self):
        from reco.replay_parquet import ReplayClock
        at = timestamp(self.at).timestamp()
        clock = ReplayClock(at, 10, now=lambda: 0)
        clock.remote_batch_control = True
        clock.wait_at_boundary(at, at + 86400)
        clock.allow_batch_resume()
        control = RemoteBatchResume(self.client, self.ctx, log=lambda row: None)
        with patch.object(replay_daily.time, "sleep", side_effect=lambda _: control.poll(clock)):
            first = replay_daily.run_daily(self.client, self.run, self.at, self.s3)
            second = replay_daily.run_daily(self.client, self.run, self.at, self.s3)
        self.assertFalse(clock.batch_wait)
        self.assertEqual(first, second)
        self.assertEqual(first["delta_version"], 0)
        self.assertEqual(first["status"], "resumed")
        self.ssh.assert_called_once()
        self.assertEqual(self.client.hlen(self.signal_key), 1)
        self.assertEqual(self.client.hlen(control.ack_key), 1)

    def test_waiting_then_job_failure_alerts_once_and_never_resumes(self):
        self.ssh.return_value.update(status="waiting")
        self.poll()
        self.notify.assert_not_called()
        self.ssh.return_value.update(status="failed")
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "Day-close failed"):
                self.poll()
        self.notify.assert_called_once()
        self.s3.get_object.assert_not_called()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_reject_wrong_run_unprocessed_or_partial_failure(self):
        for changes in ({"run_id": "other"}, {"delta_version": 1}, {"attempt": 2}, {"downstream_allowed": False},
                        {"check_rows": []}, {"check_rows": [{"result": "fail"}]}):
            self.publish(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.poll()
        self.manifest["versions"].clear()
        self.client.set(f"rec:day-close:{self.run}:manifest", canonical(self.manifest))
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.poll()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_wrong_checkpoint_does_not_start_job(self):
        self.client.hset(f"rec:replay:resume_checkpoint:{self.run}", "state", "running")
        with self.assertRaisesRegex(ValueError, "remote resume"):
            self.poll()
        self.ssh.assert_not_called()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_expired_producer_lease_during_ssh_prevents_resume(self):
        def complete(_):
            self.client.delete("rec:clock:writer")
            return self.ssh.return_value

        self.ssh.side_effect = complete
        with self.assertRaisesRegex(RuntimeError, "active writer"):
            self.poll()
        self.notify.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_corrupt_quality_receipt_or_missing_manifest_prevents_resume(self):
        self.s3.get_object.side_effect = lambda **kw: {"Body": BytesIO(b"{}")}
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.poll()
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        with self.assertRaisesRegex(ValueError, "no publication"):
            self.poll()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_ssh_one_pass_checked_plan_only_and_completed_job_reused(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        base = root / self.run
        base.mkdir()
        cmd = ["python3", "runner.py", "--run-id", self.run, "--action-topic", "behavior",
               "--automatic", "--online", "--watch", "--submit", "--silver-root", "s3a://fixture/silver"]
        (base / "launch-plan.json").write_text(canonical(dict(run_id=self.run, command_without_start_offsets=cmd)))
        offsets = base / "start-offsets.json"
        offsets.write_text(canonical(dict(run_id="old", behavior={"0": 0})))
        execute = self.enterContext(patch.object(day_close_ssh.subprocess, "run"))
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            day_close_ssh.reconcile(self.ctx, root)
        execute.assert_not_called()
        offsets.write_text(canonical(dict(run_id=self.run, behavior={"0": 0})))
        annotations = {"run-id": self.run, "utc-day": self.day, "boundary-id": self.ctx["boundary_id"],
                       "attempt": "1", "online-redis-secret": "frontend-env"}
        stages = ["wait-for-processing", "quality", "rank", "interest"]
        job = {"metadata": {"annotations": {day_close_ssh.PREFIX + k: v for k, v in annotations.items()}},
               "spec": {"template": {"spec": {"initContainers": [{"name": n} for n in stages],
                                               "containers": [{"name": "publish"}]}}},
               "status": {"conditions": [{"type": "Complete", "status": "True"}]}}
        with patch.object(day_close_ssh, "get_job", side_effect=[None, job, job]):
            for _ in range(2):
                result = day_close_ssh.reconcile(self.ctx, root)
                self.assertEqual(result["status"], "complete")
        execute.assert_called_once()
        self.assertNotIn("--watch", execute.call_args.args[0])
        self.assertIn("--start-offsets", execute.call_args.args[0])
