"""Exercise the Airflow adapter with the offline #525 table and audit fixtures."""
import json
from functools import partial
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from data06 import collect_retraining
from mlops import replay_export
import test_retraining_collection as fixtures


class Publisher(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.Collector("test_whole_chain")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.root = fixture.root / "shared"
        self.run_id = fixture.run
        self.plan = fixture.plan
        self.fetch = fixture.audits.__getitem__
        for folder in ("requests", "input", "prepared", "exports"):
            (self.root / folder / self.run_id).mkdir(parents=True)
        self.config = self.root / "plans" / (self.run_id + ".json")
        self.config.parent.mkdir()
        for key, name in (("responses", "responses.jsonl"), ("summary", "summary.json")):
            path = self.root / "requests" / self.run_id / name
            shutil.copyfile(self.plan[key], path)
            self.plan[key] = str(path)
        self.config.write_text(json.dumps(self.plan), encoding="utf8")

    def collect(self):
        collector = partial(collect_retraining.collect, fetch=self.fetch)
        with patch.object(collect_retraining, "collect", collector):
            replay_export._collect(self.root, self.run_id, str(self.config))

    def test_publish_twice(self):
        adapter = partial(replay_export.prepare, fetch=self.fetch)
        with patch.object(replay_export, "prepare", adapter):
            for _ in range(2):
                self.collect()
                replay_export._publish(self.root, self.run_id)
        self.assertTrue((self.root / "exports" / self.run_id / "data.json.sha256").is_file())
        self.assertTrue((self.root / "input" / self.run_id / "collection.json").is_file())

    def test_no_overwrite(self):
        existing = self.root / "input" / self.run_id / "requests.jsonl"
        existing.write_bytes(b"other")
        with self.assertRaises(FileExistsError):
            self.collect()
        self.assertEqual(existing.read_bytes(), b"other")
        self.assertFalse(existing.with_name("collection.json").exists())

    def test_missing_or_foreign_capture(self):
        for key, bad in (("responses", self.plan["summary"]), ("start", "2019-11-26T23:50:00Z"),
                         ("replay_run_id", "other")):
            self.config.write_text(json.dumps({**self.plan, key: bad}), encoding="utf8")
            with self.assertRaises(ValueError):
                self.collect()
        self.config.write_text(json.dumps(self.plan), encoding="utf8")
        Path(self.plan["summary"]).write_bytes(b"")
        with self.assertRaises(ValueError):
            self.collect()
