"""Exercise run_day end-to-end with a synthetic product, publisher and transport."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.llm.tests import day_guard_checks, home_chat_checks


class RetryChecks(TestCase):
    def setUp(self):
        self.case = day_guard_checks.EvidenceChecks()
        self.case.setUp()
        self.w = self.case.worker
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.publish = Mock(side_effect=self.issue)
        self.publish.edition.return_value = None
        self.call = Mock(return_value=json.dumps(home_chat_checks.response(self.case.chat.data.good[0])))

    def issue(self, day, rows, *, sources, generate):
        from ml.llm.home_reasons import prepare_home_reasons
        result = prepare_home_reasons(day, rows, sources=sources, generate=generate)
        self.publish.edition.return_value = "a" * 64
        return dict(result.metrics(), available_at=day.cutoff_utc.isoformat(), published=True)

    def submit(self, name):
        with patch.object(self.w, "load_plan", return_value=self.case.chat.plan), \
                patch.object(self.w, "complete", self.call), \
                patch.dict(os.environ, ML_HOME_VERSION_SHA256="a" * 64, ML_HOME_VERSION_FILE=__file__):
            return self.w.run_day(self.case.source, self.case.rows[:1], self.case.sources, self.publish, self.base / name)

    def test_retry_does_not_charge_and_records_zero_calls(self):
        original = self.submit("first")
        repeat = self.submit("repeat")
        self.assertEqual(repeat["receipt"], dict(original["receipt"], published=False))
        self.assertEqual(repeat["calls"], [])
        self.call.assert_called_once()
        self.publish.assert_called_once()

    def test_changed_publication_is_not_reused(self):
        self.submit("first")
        self.publish.edition.return_value = "b" * 64
        with self.assertRaises(RuntimeError):
            self.submit("repeat")
        self.call.assert_called_once()

    def test_simulated_lost_response_prevents_reissue(self):
        self.call.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.submit("first")
        with self.assertRaises(RuntimeError):
            self.submit("repeat")
        self.call.assert_called_once()

    def test_missing_completion_cannot_authorize_reissue(self):
        self.submit("first")
        self.base = self.base / "other"
        self.base.mkdir()
        with self.assertRaises(RuntimeError):
            self.submit("repeat")
        self.call.assert_called_once()

    def test_corrupted_record_prevents_reissue(self):
        self.submit("first")
        path, = self.base.glob(".home-*/confirmed.json")
        path.write_bytes(b"{")
        with self.assertRaises(RuntimeError):
            self.submit("repeat")
        self.call.assert_called_once()

    def test_missing_product_rows_are_not_replaced_by_summary(self):
        self.case.rows = []
        with self.assertRaises(ValueError):
            self.submit("empty")
        self.call.assert_not_called()
        self.publish.assert_not_called()
