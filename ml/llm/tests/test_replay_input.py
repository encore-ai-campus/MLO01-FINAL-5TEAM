"""Synthetic day-close receipts using the shared replay boundary function."""
import hashlib
import json
from unittest import TestCase


class ReplayInputChecks(TestCase):
    def setUp(self):
        from ml.llm.replay_input import from_day_close
        from reco.replay_resume import boundary_context

        self.read = from_day_close
        self.receipt = boundary_context("test", "2019-11-28T00:00:00Z", "events", {"0": 19})
        self.receipt.update(status="resumed", day="2019-11-27", job="job", delta_version=0, attempt=1,
                            completion_sha256="b" * 64, retries=0, interest="success", fallback="success",
                            quality="pass", quality_key="report")
        self.summary = dict(cutoff_utc="2019-11-28T00:00:00+00:00", version="sales", window_days=7)

    def call(self, **overrides):
        raw = json.dumps(self.summary).encode()
        return self.read(self.receipt | overrides, raw, hashlib.sha256(raw).hexdigest(), expected_run="test")

    def test_previous_day_and_next_midnight_are_valid(self):
        record = self.call()
        self.assertEqual(record.replay_run_id, "test")
        self.assertEqual(record.cutoff.isoformat(), self.summary["cutoff_utc"])
        self.assertEqual(json.loads(record.summary), self.summary)

    def test_unfinished_or_unverified_run_rejected(self):
        for wrong in (dict(status="waiting"), dict(replay_run_id="other"), dict(quality="fail"),
                      dict(day="2019-11-28"), dict(delta_version=True), dict(interest="failed"),
                      dict(fallback="failed"), dict(completion_sha256="missing")):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.call(**wrong)

    def test_same_boundary_with_changed_offsets_rejected(self):
        with self.assertRaises(ValueError):
            self.call(behavior_end_offsets={"0": 20})

    def test_stale_summary_or_unknown_digest_rejected(self):
        with self.assertRaises(ValueError):
            self.read(self.receipt, json.dumps(self.summary).encode(), "0" * 64, expected_run="test")
        self.summary["cutoff_utc"] = "2019-11-27T00:00:00Z"
        with self.assertRaises(ValueError):
            self.call()
