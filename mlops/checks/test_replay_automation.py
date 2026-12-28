"""No cluster, SSH, S3, Discord or real training. Exercise the ML and producer contracts."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import fakeredis

from mlops import replay_training
from mlops.replay_clock import ReplaySchedule
from reco.replay_resume import canonical


def stage_inputs(inputs, day):
    """ML's synthetic pair with a six-hour cutoff gap and later held-out evaluation data."""
    request, sources, s3 = inputs.request(day, raw=True)
    if day == 28:
        request["cutoff_utc"] = "2019-10-27T06:00:00Z"
    folder = inputs.output / request["run_id"]
    incoming = folder / "incoming"
    incoming.mkdir(parents=True)
    (incoming / "common-request.json").write_text(canonical(request), encoding="utf8")
    (incoming / "sources.json").write_text(canonical(sources), encoding="utf8")
    return request, folder, s3


class ReplayCase(TestCase):
    def setUp(self):
        self.env = {"REPLAY_RUN_ID": "october-synthetic", "REPLAY_FIRST_CUTOFF_UTC": "2019-10-27T01:00:00Z",
                    "REPLAY_INTERVAL_HOURS": "6", "MODEL_BUCKET": "fixture", "ML_REQUIRE_CUTOFF_MANIFESTS": "1"}
        self.enterContext(patch.dict(os.environ, self.env))
        self.schedule = ReplaySchedule.from_env(self.env)
        self.client = fakeredis.FakeRedis(decode_responses=True)
        self.addCleanup(self.client.close)
        self.run = self.schedule.run
        self.client.set("rec:clock:writer", "lease", ex=300)
        self.move("2019-10-27T01:00:00+00:00")
        self.ti = Mock()
        self.ti.get_dr_count.return_value = 0

    def move(self, at, status="replaying"):
        self.client.hset("rec:clock:current", mapping={
            "updated_at_utc": datetime.now(timezone.utc).isoformat(), "replay_time_utc": at,
            "replay_run_id": self.run, "status": status})


class ScheduleTests(ReplayCase):
    def test_all_settings_explicit_and_valid(self):
        for key in ("REPLAY_RUN_ID", "REPLAY_FIRST_CUTOFF_UTC", "REPLAY_INTERVAL_HOURS"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                ReplaySchedule.from_env({k: v for k, v in self.env.items() if k != key})
        for value in ("", "-1", "5", "06", "6.5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ReplaySchedule.from_env(dict(self.env, REPLAY_INTERVAL_HOURS=value))
        with self.assertRaises(ValueError):
            ReplaySchedule.from_env(dict(self.env, REPLAY_FIRST_CUTOFF_UTC="2019-10-27T01:00:00"))

    def test_explicit_first_and_six_hour_ticks_even_if_clock_jumps(self):
        self.move("2019-10-27T00:59:59Z")
        self.assertFalse(replay_training.due_now(self.client, self.schedule))
        self.move("2019-10-27T13:01:00Z")
        self.assertEqual([cutoff for _, cutoff, _ in replay_training._pending(self.client, self.schedule)],
                         [f"2019-10-27T{hour}:00:00Z" for hour in ("01", "07", "13")])

    def test_no_other_replay_pause_or_stale_heartbeat(self):
        for state in ("waiting_daily_batch", "operator_paused", "no_replay"):
            self.move("2019-10-28T00:00:00Z", state)
            self.assertFalse(replay_training.due_now(self.client, self.schedule))
        self.move("2019-10-28T00:00:00Z")
        self.client.hset("rec:clock:current", "replay_run_id", "other")
        self.assertFalse(replay_training.due_now(self.client, self.schedule))
        self.move("2019-10-28T00:00:00Z")
        self.client.hset("rec:clock:current", "updated_at_utc", "2019-10-28T00:00:00Z")
        with self.assertRaisesRegex(RuntimeError, "Stale"):
            replay_training.due_now(self.client, self.schedule)

    def test_busy_then_lost_trigger_and_different_retry(self):
        self.ti.get_dr_count.return_value = 1
        self.assertIsNone(replay_training.next_training(self.client, self.schedule, self.ti, None))
        self.ti.get_dr_count.return_value = 0
        spec = dict(run_id="ml-1", input_manifests={}, input_check={})
        with patch.object(replay_training, "prepare_due", return_value=spec):
            for _ in range(2):
                self.assertEqual(replay_training.next_training(self.client, self.schedule, self.ti, None), spec)
            spec["run_id"] = "ml-2"
            with self.assertRaisesRegex(ValueError, "already owns"):
                replay_training.next_training(self.client, self.schedule, self.ti, None)
        self.assertEqual(self.client.hlen("rec:replay:training:" + self.run), 1)

    def test_training_started_during_preparation_leaves_cutoff_unclaimed(self):
        self.ti.get_dr_count.side_effect = [0, 1]
        with patch.object(replay_training, "prepare_due", return_value={"run_id": "race"}):
            self.assertIsNone(replay_training.next_training(self.client, self.schedule, self.ti, None))
        self.assertFalse(self.client.exists("rec:replay:training:" + self.run))

    def test_failed_run_waits_for_recovery_and_does_not_queue_later_cutoff(self):
        key = "rec:replay:training:" + self.run
        self.client.hset(key, self.env["REPLAY_FIRST_CUTOFF_UTC"], canonical({"run_id": "failed-ml"}))
        self.move("2019-10-27T07:00:00Z")
        self.ti.get_dr_count.side_effect = [0, 1]
        self.ti.get_dagrun_state.return_value = "failed"
        with self.assertRaisesRegex(RuntimeError, "failed-ml"):
            replay_training.next_training(self.client, self.schedule, self.ti, None)
        self.assertEqual(self.client.hlen(key), 1)

    def test_boolean_attempt_is_not_the_first_audit(self):
        from mlops.quality_publication import load_audit
        from ml.retraining.tests.test_cutoff_claims import ConditionalObjects

        s3 = ConditionalObjects()
        spec = dict(run_id="ml-1", snapshot_id="snapshot", delta_versions={"silver_behavior": 0})
        s3.objects["fixture", "quality/ml-1/snapshot/1.json"] = canonical({**spec, "attempt": True}).encode()
        with self.assertRaisesRegex(ValueError, "does not belong"):
            load_audit(s3, "fixture", {**spec, "audit_attempt": 1})

    def test_missing_or_ambiguous_incoming_stops_before_claim(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, ML_RETRAINING_OUTPUT_ROOT=str(root)))
        def run():
            replay_training.next_training(self.client, self.schedule, self.ti, None)
        with self.assertRaisesRegex(FileNotFoundError, "common-request"):
            run()
        for name in ("ml-1", "ml-2"):
            folder = root / name / "incoming"
            folder.mkdir(parents=True)
            (folder / "common-request.json").write_text(canonical(dict(
                mode="demo", replay_run_id=self.run, cutoff_utc=self.env["REPLAY_FIRST_CUTOFF_UTC"], run_id=name)))
            if name == "ml-1":
                with self.assertRaisesRegex(FileNotFoundError, "sources.json"):
                    run()
        with self.assertRaisesRegex(ValueError, "Multiple"):
            run()
        self.assertFalse(self.client.exists("rec:replay:training:" + self.run))

    def test_two_actual_preflights_retain_paths_hashes_and_run_ids(self):
        from ml.retraining.tests.test_cutoff_inputs import CutoffInputsTests, ref
        from ml.retraining.quality_inputs import load_quality_audit

        inputs = CutoffInputsTests()
        self.addCleanup(inputs.doCleanups)
        inputs.setUp()
        schedule = ReplaySchedule.from_env(dict(self.env, REPLAY_FIRST_CUTOFF_UTC="2019-10-27T00:00:00Z"))
        history = set()
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: len(history.intersection(run_ids))
        self.ti.get_dagrun_state.return_value = "success"
        for day in (27, 28):
            request, folder, s3 = stage_inputs(inputs, day)
            self.move(request["cutoff_utc"])
            spec = replay_training.next_training(self.client, schedule, self.ti, s3)
            self.assertEqual(spec, json.loads((folder / "inputs/request.json").read_bytes()))
            self.assertEqual(spec["run_id"], f"replay-{day}")
            self.assertEqual(spec["cutoff_utc"], request["cutoff_utc"])
            for model in ("conversion_model", "rec_model"):
                self.assertEqual(spec["input_manifests"][model], ref(folder / "inputs" / (model + ".json")))
            self.assertEqual(spec["input_check"], ref(folder / "inputs/check.json"))
            self.assertEqual(load_quality_audit(s3, "fixture", spec)["run_id"], spec["run_id"])
            history.add(spec["run_id"])
            self.assertIsNone(replay_training.next_training(self.client, schedule, self.ti, s3))
            self.assertFalse(replay_training.due_now(self.client, schedule))
        self.assertEqual(self.client.hlen("rec:replay:training:" + self.run), 2)
