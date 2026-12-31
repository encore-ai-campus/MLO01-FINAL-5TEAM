"""ML boundary checks with an in-memory publisher and a recorded clock."""
from dataclasses import replace
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock

from ml.llm.tests import home_chat_checks


class BridgeChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.daily_bridge import DailyCallbacks, PublishedDay, publish_day

        self.execute = publish_day
        self.ex = home_chat_checks.ChatChecks()
        self.ex.setUp()
        day = self.ex.day
        self.stamp = day.cutoff_utc
        raw = json.dumps({"cutoff_utc": self.stamp.isoformat(), "version": day.source_version})
        self.record = PublishedDay(day.replay_run_id, self.stamp, raw)
        self.send = Mock(return_value=json.dumps(home_chat_checks.response(self.ex.data.good[0])))
        self.write = Mock()
        self.args = dict(plan=self.ex.plan, sources=self.ex.sources,
                         callbacks=DailyCallbacks(self.send, self.write))

    def test_wrong_boundary_stops_before_calls(self):
        bad = replace(self.record, cutoff=self.stamp + timedelta(days=1))
        with self.assertRaises(ValueError):
            self.execute(bad, self.ex.data.rows, **self.args)
        self.write.assert_not_called()
        self.send.assert_not_called()

    def test_empty_rows_never_publish(self):
        for rows in [None, {}, "", [], iter(())]:
            with self.assertRaises(ValueError):
                self.execute(self.record, rows, **self.args)
        self.write.assert_not_called()
        self.send.assert_not_called()

    def test_bad_receipt_cannot_mark_a_day_successful(self):
        day = self.ex.day
        receipt = dict(replay_run_id=day.replay_run_id, cutoff_utc=self.stamp.isoformat(),
                       generation_version=day.generation_version, source_version=day.source_version,
                       passed=1, rejected=0, generated=1, rejection_counts={}, published=False,
                       pass_rate=1.0, available_at=self.stamp.isoformat())
        for change in [dict(generated=True), dict(published=1), dict(pass_rate=0.5),
                       dict(rejection_counts={"bad": 1}), dict(passed=0), dict(available_at=None)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.write.return_value = receipt | change
                self.execute(self.record, self.ex.data.rows[:1], **self.args)

    def test_publisher_gets_callback_and_version_once(self):
        def publish(day, rows, *, sources, generate):
            from ml.llm.home_reasons import prepare_home_reasons

            self.assertEqual(day, self.ex.day)
            result = prepare_home_reasons(day, rows, sources=sources, generate=generate)
            return dict(result.metrics(), published=True, available_at=day.cutoff_utc.isoformat())

        self.write.side_effect = publish
        r = self.execute(self.record, self.ex.data.rows[:1], **self.args)
        self.assertEqual(r["passed"], 1)
        self.write.assert_called_once()
        self.send.assert_called_once()

    def test_wrong_publication_version_fails(self):
        self.write.return_value = {"generation_version": "other"}
        with self.assertRaises(ValueError):
            self.execute(self.record, self.ex.data.rows[:1], **self.args)

    def test_early_release_fails(self):
        def publish(day, rows, *, sources, generate):
            from ml.llm.home_reasons import prepare_home_reasons

            result = prepare_home_reasons(day, rows, sources=sources, generate=generate)
            return dict(result.metrics(), published=True,
                        available_at=(self.stamp - timedelta(seconds=1)).isoformat())

        self.write.side_effect = publish
        with self.assertRaises(ValueError):
            self.execute(self.record, self.ex.data.rows[:1], **self.args)

    def test_mismatched_run_rejected_before_publication(self):
        raw = json.loads(self.record.summary)
        bad = replace(self.record, summary=json.dumps(raw | {"replay_run_id": "wrong"}))
        with self.assertRaises(ValueError):
            self.execute(bad, self.ex.data.rows, **self.args)
        self.write.assert_not_called()
