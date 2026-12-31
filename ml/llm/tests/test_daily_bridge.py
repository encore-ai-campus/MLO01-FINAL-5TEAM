"""Offline boundary tests. The full product validator runs in daily_bridge_checks."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from unittest import TestCase
from unittest.mock import Mock


class DailyBridgeTests(TestCase):
    def setUp(self):
        from ml.llm.daily_bridge import DailyCallbacks, PublishedDay, publish_day
        from ml.llm.home_chat import ChatPlan

        self.stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.plan = ChatPlan("base", "pinned-deployment", 48, 0)
        self.summary = dict(version="v1", cutoff_utc=self.stamp.isoformat(), replay_run_id="run")
        self.record = PublishedDay("run", self.stamp, json.dumps(self.summary))
        self.receipt = dict(replay_run_id="run", source_version="v1", cutoff_utc=self.stamp.isoformat(),
                            generation_version=self.plan.version, available_at=self.stamp.isoformat(),
                            generated=1, passed=1, rejected=0, pass_rate=1.0, rejection_counts={}, published=True)
        self.publish = Mock(return_value=self.receipt)
        self.send = Mock()
        self.callbacks = DailyCallbacks(self.send, self.publish)
        self.execute = publish_day
        self.rows = (("viewed_brand", {"product_id": "test"}),)
        self.sources = object()

    def submit(self):
        return self.execute(self.record, iter(self.rows), plan=self.plan,
                            sources=self.sources, callbacks=self.callbacks)

    def test_publisher_gets_callback_and_version_once(self):
        from libs.llm.reason_check import REASONS
        from ml.llm.home_reasons import ReasonPrompt
        from ml.llm.tests.home_chat_checks import response

        text = "자주 보시는 {브랜드} 상품이에요."
        self.send.return_value = json.dumps(response(text))
        self.assertEqual(self.submit(), self.receipt)
        self.publish.assert_called_once()
        args, kwargs = self.publish.call_args
        day, rows = args
        self.assertEqual((day.replay_run_id, day.source_version, day.generation_version),
                         ("run", "v1", self.plan.version))
        self.assertEqual(rows, self.rows)
        self.assertIs(kwargs["sources"], self.sources)
        self.send.assert_not_called()
        prompt = ReasonPrompt("viewed_brand", *REASONS["viewed_brand"], ())
        self.assertEqual(kwargs["generate"](prompt), text)
        self.send.assert_called_once()

    def test_early_release_fails(self):
        self.receipt["available_at"] = (self.stamp - timedelta(microseconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "precedes cutoff"):
            self.submit()

    def test_stale_version_fails(self):
        for field in ("generation_version", "source_version", "replay_run_id", "cutoff_utc"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.publish.return_value = self.receipt | {field: "other"}
                self.submit()

    def test_inconsistent_counts_fail(self):
        for change in (dict(passed=True), dict(generated=2), dict(rejected=-1), dict(pass_rate=0.5),
                       dict(rejection_counts={"reason": 1}), dict(published=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.publish.return_value = self.receipt | change
                self.submit()

    def test_empty_iterator_does_not_publish(self):
        self.rows = ()
        with self.assertRaises(ValueError):
            self.submit()
        self.publish.assert_not_called()

    def test_mismatched_day_or_run_stops_before_publish(self):
        for change in (dict(replay_run_id="other"), dict(cutoff_utc="2025-12-31T00:00:00Z")):
            self.record = replace(self.record, summary=json.dumps(self.summary | change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.submit()
        self.publish.assert_not_called()
        self.send.assert_not_called()

    def test_publisher_timeout_is_not_retried(self):
        self.publish.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.submit()
        self.publish.assert_called_once()
