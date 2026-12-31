"""Offline integration checks with the common product validator installed."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.llm.tests import home_chat_checks, test_replay_input


class EvidenceChecks(TestCase):
    def setUp(self):
        from ml.llm import reason_worker as worker
        self.worker = worker
        self.chat = home_chat_checks.ChatChecks()
        self.chat.setUp()
        replay = test_replay_input.ReplayInputChecks()
        replay.setUp()
        raw = json.dumps(replay.summary).encode()
        self.source = worker.DayInput("test", replay.receipt, raw, sha256(raw).hexdigest())
        self.rows = self.chat.data.rows
        self.sources = self.chat.sources

    def check(self):
        return self.worker.preflight_day(self.source, iter(self.rows), self.chat.plan, self.sources)

    def test_all_kinds_without_endpoint_or_publish(self):
        with patch.object(self.worker, 'HTTPSConnection') as conn:
            result = self.check()
            self.assertEqual(result["products"], 1)
            self.assertEqual(sum(result["kinds"].values()), 6)
            self.assertEqual(result["summary_sha256"], self.source.summary_sha256)
            conn.assert_not_called()

    def test_missing_or_ineligible_policy(self):
        for name in ("brand_label", "minimum_ratio", "behavior", "category_limit"):
            self.sources = replace(self.chat.sources, **{name: None})
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.check()

    def test_snapshot_drift(self):
        self.chat.data.stats["source_version"] = "another"
        with self.assertRaises(ValueError):
            self.check()

    def test_changed_policy_changes_input_identity(self):
        before = self.check()
        self.chat.data.limit = replace(self.chat.data.limit, maximum=self.chat.data.limit.maximum + 1)
        self.assertNotEqual(self.check()["input_sha256"], before["input_sha256"])

    def test_invalid_last_row_never_contacts_publisher(self):
        self.rows[-1] = ("price_drop", "{}")
        publish = Mock()
        with TemporaryDirectory() as tmp, patch.object(self.worker, "load_plan", return_value=self.chat.plan), \
                patch.dict("os.environ", ML_HOME_VERSION_SHA256="a" * 64, ML_HOME_VERSION_FILE=__file__):
            with self.assertRaises(ValueError):
                self.worker.run_day(self.source, self.rows, self.sources, publish, Path(tmp)/"try")
        publish.assert_not_called()
