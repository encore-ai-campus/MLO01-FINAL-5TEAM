"""Test #286 receipts, the real producer's resume protocol and the restricted SSH entry point."""
import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, ReadTimeoutError

from mlops import replay_daily
from mlops.checks.test_replay_automation import ReplayCase
from mlops.deploy.airflow import day_close_ssh
from reco.replay_boundaries import record_boundary
from reco.replay_resume import RemoteBatchResume, boundary_context, canonical, timestamp


class AlertTests(TestCase):
    def test_only_send_sanitized_failure_summary_to_the_existing_webhook(self):
        event = dict(replay_run_id="example", day="2019-11-01", attempt=3, retries=2, delta_version=0,
                     reason="Pod evicted", airflow_run_id="local-303", unrelated="private")
        with patch.object(Path, "read_text", return_value="https://example.invalid/test") as read, \
                patch.object(replay_daily, "urlopen", return_value=BytesIO(b'{"id":"test"}')) as send:
            replay_daily.notify_failure(event)
        read.assert_called_once()
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/test?wait=true")
        payload = json.loads(request.data)
        self.assertEqual(payload["allowed_mentions"]["parse"], [])
        for value in ("example", "local-303", "2019-11-01", "시도 3", "재시도 2회", "Delta 0", "Pod evicted"):
            self.assertIn(value, payload["content"])
        self.assertNotIn("private", payload["content"])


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
        self.pin = dict(delta_version=0, completion_sha256="f" * 64, silver=self.silver)
        self.ssh.return_value = dict(observed_job=True, pin=self.pin, job="day-close", status="complete", day=self.day, run_id=self.run,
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

    def poll(self, airflow_run="airflow-local", try_number=1):
        return replay_daily.poll_daily(self.client, self.schedule, self.s3, airflow_run, try_number)

    def resume_on_sleep(self):
        from reco.replay_parquet import ReplayClock

        at = timestamp(self.at).timestamp()
        clock = ReplayClock(at, 10, now=lambda: 0)
        clock.remote_batch_control = True
        clock.wait_at_boundary(at, at + 86400)
        clock.allow_batch_resume()
        control = RemoteBatchResume(self.client, self.ctx, log=lambda row: None)
        timer = self.enterContext(patch.object(replay_daily, "time", wraps=replay_daily.time))
        timer.sleep.side_effect = lambda _: control.poll(clock)
        timer.time.return_value = 10
        return timer.sleep

    def failed(self, attempt=1, transient=True, **changes):
        return {**self.ssh.return_value, "job": f"failed-{attempt}", "status": "failed",
                "attempt": attempt, "transient": transient, "stages": {"quality": "success"}, **changes}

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
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        failed = self.failed(transient=False, stages={"quality": "exit-1"})
        self.ssh.side_effect = [dict(failed, status="waiting"), failed]
        with patch.object(replay_daily.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "Day-close failed"):
                self.poll()
            sleep.assert_called_once_with(replay_daily.POLL_SECONDS)
        with self.assertRaises(replay_daily.DailyBlocked):
            self.poll("next-minute")
        self.assertEqual(self.ssh.call_count, 2)
        self.notify.assert_called_once()
        event = self.notify.call_args.args[0]
        self.assertEqual((event["day"], event["attempt"], event["retries"]), (self.day, 1, 0))
        self.assertEqual(event["stages"], {"quality": "exit-1"})
        self.s3.get_object.assert_not_called()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_two_disruptions_then_success_same_snapshot_with_attempt_logs(self):
        sleep = self.resume_on_sleep()
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        responses = iter([self.failed(), self.failed(2), dict(self.ssh.return_value, attempt=3)])

        def respond(request):
            self.assertFalse(self.client.exists(self.signal_key))
            response = next(responses)
            self.assertEqual(request["attempt"], response["attempt"])
            self.assertEqual(request["pin"], self.pin if request["attempt"] > 1 else None)
            if request["attempt"] == 3:
                self.publish(attempt=3)
            return response

        self.ssh.side_effect = respond
        with self.assertLogs(level="INFO") as log:
            result = self.poll()
        rows = [json.loads(line.split("day_close=")[1]) for line in log.output if "day_close=" in line]
        self.assertEqual([(e["status"], e["attempt"], e["retries"]) for e in rows],
                         [("failed", 1, 0), ("failed", 2, 1), ("success", 3, 2)])
        self.assertTrue(all(e["delta_version"] == 0 and e["airflow_run_id"] == "airflow-local"
                            and e["replay_run_id"] == self.run and e["day"] == self.day for e in rows))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [45, 45, 1])
        self.assertEqual(result["attempt"], 3)
        progress = json.loads(self.client.hget(f"rec:replay:daily_progress:{self.run}", self.at))
        self.assertEqual((progress["status"], progress["retries"], progress["attempt"]), ("resumed", 2, 3))
        self.assertNotIn("retry_at", progress)
        self.assertEqual(self.client.hlen(self.signal_key), 1)
        self.notify.assert_not_called()

    def test_retry_exhaustion_blocks_later_ticks_until_original_task_is_cleared(self):
        sleep = self.resume_on_sleep()
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        self.ssh.side_effect = [self.failed(n) for n in (1, 2, 3)]
        with self.assertRaisesRegex(RuntimeError, "Day-close failed"):
            self.poll()
        for run, number in (("next-minute", 1), ("other", 2), ("airflow-local", 1)):
            with self.assertRaises(replay_daily.DailyBlocked):
                self.poll(run, number)
        self.assertFalse(self.client.exists(self.signal_key))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [45, 45])
        self.assertEqual(self.ssh.call_count, 3)
        self.notify.assert_called_once()
        self.assertEqual(self.notify.call_args.args[0]["retries"], 2)
        self.publish(attempt=4)
        self.ssh.side_effect = [dict(self.ssh.return_value, attempt=4)]
        self.assertEqual(self.poll(try_number=2)["status"], "resumed")
        self.assertEqual(self.ssh.call_args.args[0]["pin"], self.pin)
        self.assertEqual(self.ssh.call_args.args[0]["attempt"], 4)

    def test_ssh_and_s3_reconnect_to_same_job_and_share_one_budget(self):
        sleep = self.resume_on_sleep()
        self.ssh.side_effect = [replay_daily.TemporaryFailure(), self.ssh.return_value, self.ssh.return_value]
        get = self.s3.get_object.side_effect
        self.s3.get_object.side_effect = [ReadTimeoutError(endpoint_url="fixture"), get()]
        self.assertEqual(self.poll()["status"], "resumed")
        self.assertEqual([call.args[0]["attempt"] for call in self.ssh.call_args_list], [1, 1, 1])
        self.assertEqual(self.ssh.call_args.args[0]["pin"], self.pin)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [45, 45, 1])
        self.notify.assert_not_called()

    def test_interrupted_worker_keeps_the_remaining_delay_attempt_and_retry_limit(self):
        class WorkerLost(BaseException):
            pass

        self.client.delete(f"rec:day-close:{self.run}:manifest")
        self.ssh.side_effect = [self.failed(n) for n in (1, 2, 3)]
        with patch.object(replay_daily, "time", wraps=replay_daily.time) as timer:
            timer.time.return_value = 1000
            timer.sleep.side_effect = WorkerLost
            with self.assertRaises(WorkerLost):
                self.poll()
            timer.sleep.assert_called_once_with(45)
            timer.time.return_value = 1030
            timer.sleep.side_effect = None
            timer.sleep.return_value = None
            with self.assertRaisesRegex(RuntimeError, "Day-close failed"):
                self.poll("replacement")
            self.assertEqual([c.args[0] for c in timer.sleep.call_args_list], [45, 15, 45])
        self.assertEqual([c.args[0]["attempt"] for c in self.ssh.call_args_list], [1, 2, 3])
        self.assertEqual(self.ssh.call_args.args[0]["pin"], self.pin)
        self.notify.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_processing_proof_must_match_the_published_delta_even_when_quality_passed(self):
        self.ssh.return_value["pin"] = dict(self.pin, delta_version=7)
        with self.assertRaisesRegex(ValueError, "Published Delta version"):
            self.poll()
        self.ssh.assert_called_once()
        self.notify.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_late_boundary_and_job_are_both_awaited_in_the_same_task(self):
        key = f"rec:replay:boundaries:{self.run}"
        self.client.hdel(key, self.at)
        self.ssh.side_effect = [dict(self.ssh.return_value, status="waiting"), self.ssh.return_value]
        sleep = self.resume_on_sleep()
        resume = sleep.side_effect

        def advance(seconds):
            if not self.client.hexists(key, self.at):
                self.ssh.assert_not_called()
                record_boundary(self.client, self.ctx, kind="day_boundary")
            else:
                resume(seconds)

        sleep.side_effect = advance
        self.assertEqual(self.poll()["status"], "resumed")
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [20, 20, 1])
        self.assertEqual(self.client.hlen(self.signal_key), 1)
        self.notify.assert_not_called()

    def test_unauthorized_s3_is_not_transient_and_discord_error_keeps_original_failure(self):
        self.s3.get_object.side_effect = ClientError({"ResponseMetadata": {"HTTPStatusCode": 403}}, "GetObject")
        self.notify.side_effect = [RuntimeError("webhook unavailable"), None]
        with self.assertRaises(ClientError):
            self.poll()
        for _ in range(2):
            with self.assertRaises(replay_daily.DailyBlocked):
                self.poll("next")
        self.assertEqual(self.notify.call_count, 2)
        self.ssh.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_missing_pin_or_already_published_job_never_advances(self):
        self.ssh.side_effect = [self.failed()]
        with self.assertRaisesRegex(ValueError, "already published"):
            self.poll()
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        self.ssh.side_effect = [self.failed(pin=None)]
        with self.assertRaisesRegex(RuntimeError, "Day-close failed"):
            self.poll(try_number=2)
        self.assertEqual(self.ssh.call_count, 2)
        self.assertFalse(self.client.exists(self.signal_key))

    def test_snapshot_drift_on_retry_fails_before_resume(self):
        self.resume_on_sleep()
        self.client.delete(f"rec:day-close:{self.run}:manifest")
        self.ssh.side_effect = [self.failed(), dict(self.ssh.return_value, attempt=2,
                                                   pin=dict(self.pin, delta_version=1))]
        with self.assertRaisesRegex(ValueError, "pinned Delta"):
            self.poll()
        self.ssh.assert_called()
        self.notify.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_active_job_timeout_stays_paused(self):
        self.ssh.return_value.update(status="waiting")
        with patch.object(replay_daily, "time") as timer:
            timer.monotonic.side_effect = [0, 0, replay_daily.WAIT_SECONDS]
            with self.assertRaisesRegex(TimeoutError, "one hour"):
                self.poll()
        self.ssh.assert_called_once()
        self.notify.assert_called_once()
        self.assertFalse(self.client.exists(self.signal_key))

    def test_reject_wrong_run_unprocessed_or_partial_failure(self):
        for changes in ({"run_id": "other"}, {"delta_version": 1}, {"attempt": 2}, {"downstream_allowed": False},
                        {"check_rows": []}, {"check_rows": [{"result": "fail"}]}):
            self.publish(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay_daily.run_daily(self.client, self.run, self.at, self.s3)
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
            self.poll(try_number=2)
        self.assertFalse(self.client.exists(self.signal_key))

    def plan(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        base = root / self.run
        base.mkdir()
        cmd = ["python3", "runner.py", "--run-id", self.run, "--action-topic", "behavior",
               "--automatic", "--online", "--watch", "--submit", "--silver-root", "s3a://fixture/silver"]
        (base / "launch-plan.json").write_text(canonical(dict(run_id=self.run, command_without_start_offsets=cmd)))
        offsets = base / "start-offsets.json"
        offsets.write_text(canonical(dict(run_id=self.run, behavior={"0": 0})))
        self.execute = self.enterContext(patch.object(day_close_ssh.subprocess, "run"))
        return root

    def job(self, attempt, condition):
        annotations = {"run-id": self.run, "utc-day": self.day, "boundary-id": self.ctx["boundary_id"],
                       "attempt": str(attempt), "online-redis-secret": "frontend-env",
                       "completion-file": f"/state/day-close-input/{self.run}/{self.day}/processing-{self.ctx['boundary_id']}.json"}
        stages = ["wait-for-processing", "quality", "rank", "interest"]
        return {"metadata": {"uid": "abc", "annotations": {day_close_ssh.PREFIX + k: v for k, v in annotations.items()}},
               "spec": {"template": {"spec": {"initContainers": [{"name": n} for n in stages],
                                               "containers": [{"name": "publish"}]}}},
               "status": {"conditions": [{"type": condition, "status": "True"}]}}

    def test_ssh_one_pass_checked_plan_only_and_completed_job_reused(self):
        root = self.plan()
        job = self.job(1, "Complete")
        self.enterContext(patch.object(day_close_ssh, "read_pin", return_value=self.pin))
        with patch.object(day_close_ssh, "get_job", side_effect=[None, job, job]):
            for _ in range(2):
                result = day_close_ssh.reconcile(self.ctx, root)
                self.assertEqual(result["status"], "complete")
        self.execute.assert_called_once()
        self.assertNotIn("--watch", self.execute.call_args.args[0])
        self.assertIn("--start-offsets", self.execute.call_args.args[0])

    def test_wrong_plan_and_missing_observed_job_never_submit(self):
        root = self.plan()
        with patch.object(day_close_ssh, "get_job", return_value=None):
            with self.assertRaisesRegex(ValueError, "disappeared"):
                day_close_ssh.reconcile(dict(self.ctx, observed_job=True), root)
            with self.assertRaisesRegex(ValueError, "already published"):
                day_close_ssh.reconcile(dict(self.ctx, published=True), root)
        offsets = root / self.run / "start-offsets.json"
        offsets.write_text(canonical(dict(run_id="old", behavior={"0": 0})))
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            day_close_ssh.reconcile(self.ctx, root)
        self.execute.assert_not_called()

    def evidence(self, version=0):
        return canonical(dict(
            replay_run_id=self.run, boundary_id=self.ctx["boundary_id"], complete_before_utc=self.at,
            source_end_offsets={"0": [0, 42]}, all_stages_drained=True, coverage_checked=True,
            delta_versions={"behavior_raw": 7, "silver_behavior": version})).encode()

    def test_ssh_retry_same_processing_file_and_prior_terminal_failure(self):
        root = self.plan()
        body = self.evidence()
        request = dict(self.ctx, attempt=2, pin=dict(self.pin, completion_sha256=hashlib.sha256(body).hexdigest()))
        previous, complete = self.job(1, "Failed"), self.job(2, "Complete")
        with patch.object(day_close_ssh, "kubectl", return_value=body) as read, \
                patch.object(day_close_ssh, "get_job", side_effect=[None, previous, complete, complete]):
            result = day_close_ssh.reconcile(request, root)
            self.assertEqual(result["pin"], request["pin"])
            self.assertEqual(result, day_close_ssh.reconcile(request, root))
            self.assertEqual(len({call.args[-1] for call in read.call_args_list}), 1)
        self.execute.assert_called_once()
        command = self.execute.call_args.args[0]
        self.assertEqual(command[command.index("--retry-day") + 1], self.day)
        self.assertEqual(command[command.index("--attempt") + 1], "2")

    def test_ssh_refuses_live_job_wrong_version_invalid_offset_or_missing_evidence(self):
        root = self.plan()
        request = dict(self.ctx, attempt=2, pin=dict(self.pin, completion_sha256=hashlib.sha256(self.evidence()).hexdigest()))
        for condition, data in (("Running", self.evidence()), ("Complete", self.evidence()),
                                ("Failed", self.evidence(1)), ("Failed", self.evidence(True)),
                                ("Failed", self.evidence().replace(b"[0,42]", b"[0,43]")),
                                ("Failed", self.evidence().replace(b'"behavior_raw":7', b'"behavior_raw":8'))):
            with self.subTest(condition=condition, data=data), \
                    patch.object(day_close_ssh, "get_job", side_effect=[None, self.job(1, condition)]), \
                    patch.object(day_close_ssh, "kubectl", return_value=data), self.assertRaises(ValueError):
                day_close_ssh.reconcile(request, root)
        with patch.object(day_close_ssh, "get_job", return_value=None), self.assertRaises(ValueError):
            day_close_ssh.reconcile(dict(self.ctx, attempt=2), root)
        self.execute.assert_not_called()

    def test_ssh_only_retries_confirmed_disruption_after_processing(self):
        root = self.plan()
        job = self.job(1, "Failed")
        for reason, code, transient in (("Evicted", 0, True), ("NodeLost", 0, True),
                                         ("Evicted", 1, False), ("Error", 0, False), ("OOMKilled", 137, False)):
            pod = {"metadata": {"ownerReferences": [{"uid": "abc"}], "creationTimestamp": "2026-01-01"},
                   "status": {"reason": reason, "initContainerStatuses": [
                       {"name": "wait-for-processing", "state": {"terminated": {"exitCode": 0}}},
                       {"name": "quality", "state": {"terminated": {"exitCode": code}}}]}}
            with self.subTest(reason=reason, code=code), \
                    patch.object(day_close_ssh, "get_job", return_value=job), \
                    patch.object(day_close_ssh, "kubectl", side_effect=[canonical({"items": [pod]}), self.evidence()]):
                result = day_close_ssh.reconcile(self.ctx, root)
                self.assertEqual(result["transient"], transient)
                self.assertEqual(result["pin"]["delta_version"], 0)
        self.execute.assert_not_called()
