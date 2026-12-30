"""Exercise the packaged monthly publisher with local Delta and in-memory quality audits."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from data06.export_retraining import digest
from data06.prepare_retraining import SHORT_START, TRAINING_RUN
from ml.retraining.replay_handoff import _TIMES
from mlops import replay_export as exporter


class MonthlyPublisher(unittest.TestCase):
    def setUp(self):
        tests = Path(__file__).resolve().parents[2] / "data-pipeline/tests/retraining"
        self.enterContext(patch.object(sys, "path", [str(tests), *sys.path]))
        from test_retraining_pair import Pair

        pair = Pair("test_dual")
        self.addCleanup(pair.doCleanups)
        pair.setUp()
        self.f = pair.f
        self.run_id = self.f.run
        self.root = self.f.root / "shared"
        for name in ("input", "prepared", "exports", "requests"):
            (self.root / name / self.run_id).mkdir(parents=True)
        self.source = self.root / "input" / TRAINING_RUN
        pair.old.rename(self.source)
        self.config = self.root / "plans" / (self.run_id + ".json")
        self.config.parent.mkdir()
        self.config.write_text(json.dumps(dict(replay_run_id=self.run_id, start=SHORT_START, auto_plan=True)))
        self.enterContext(patch.dict(os.environ, pair.env, TRAINING_SOURCE=str(self.source)))

    def live(self):
        import pyarrow.parquet as pq
        from deltalake import write_deltalake

        for name, ref in self.f.plan["tables"].items():
            uri = str(self.f.root / name)
            table = pq.read_table(ref["parquet"])
            write_deltalake(uri, table)
            for _ in range(ref["version"]):
                write_deltalake(uri, table, mode="overwrite")
            write_deltalake(uri, table.slice(0, 0), mode="overwrite")
            ref["uri"] = uri
        env, _ = self.f.auto_inputs()
        self.enterContext(patch.dict(os.environ, env))
        log = self.root / "requests" / self.run_id / "responses.jsonl"
        (self.f.src / log.name).rename(log)
        self.f.src.rename(self.root / self.run_id)
        writer = self.enterContext(log.open("ab"))
        writer.write(b'{"pending":')
        writer.flush()
        return writer

    def publish(self):
        fetch = self.f.audits.__getitem__
        exporter._collect(self.root, self.run_id, str(self.config), fetch)
        exporter._publish(self.root, self.run_id, fetch)

    def history(self):
        return {p.relative_to(self.source): digest(p) for p in self.source.rglob("*") if p.is_file()}

    def test_live_split_export(self):
        writer = self.live()
        before = self.history()
        self.publish()
        self.publish()
        self.assertFalse(writer.closed)
        self.assertEqual(self.history(), before)
        output = self.root / "exports" / self.run_id
        manifest = output / "data.json"
        self.assertEqual(digest(manifest), (output / "data.json.sha256").read_text().strip())
        data = json.loads(manifest.read_bytes())
        self.assertEqual(data["training_replay_run_id"], TRAINING_RUN)
        self.assertEqual(data["replay_run_id"], self.run_id)
        self.assertEqual(set(data["cutoffs"]), set(_TIMES))
        for name, sha in data["verified_hashes"].items():
            self.assertEqual(digest(output / name), sha)
        for t in _TIMES:
            h = t[11:13]
            for label, run in [("", TRAINING_RUN), ("evaluation-", self.run_id)]:
                path = output / h / "recommendation" / (h + "-" + label + "requests.review.jsonl")
                self.assertEqual({json.loads(row)["replay_run_id"] for row in path.read_bytes().splitlines()}, {run})

    def test_missing_or_redirected_history(self):
        for source in ("", str(self.root / TRAINING_RUN), str(self.root / "input" / self.run_id)):
            with patch.dict(os.environ, TRAINING_SOURCE=source), self.assertRaises(ValueError):
                self.publish()

    def test_history_cannot_become_output(self):
        with self.assertRaises(ValueError):
            exporter._live_plan(self.root, TRAINING_RUN, {}, None)

    def test_incomplete_responses(self):
        writer = self.live()
        writer.close()
        log = Path(writer.name)
        log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:-2]))
        with self.assertRaisesRegex(ValueError, "Incomplete November responses"):
            self.publish()
        self.assertFalse((self.root / "exports" / self.run_id / "data.json.sha256").exists())


class FullMonthPublisher(unittest.TestCase):
    def setUp(self):
        tests = Path(__file__).resolve().parents[2] / "data-pipeline/tests/retraining"
        self.enterContext(patch.object(sys, "path", [*sys.path, str(tests)]))
        from test_retraining_collection import Collector

        f = self.fixture = Collector()
        self.addCleanup(f.doCleanups)
        f.setUp()
        env, _ = f.auto_inputs()
        self.run = f.run
        self.root = f.root / "shared"
        for name in ("input", "prepared", "exports", "requests"):
            (self.root / name / self.run).mkdir(parents=True)
        self.log = self.root / "requests" / self.run / "responses.jsonl"
        (f.src / "responses.jsonl").rename(self.log)
        f.src.rename(self.root / self.run)
        self.config = self.root / "plans" / (self.run + ".json")
        self.config.parent.mkdir()
        self.enterContext(patch.dict(os.environ, env, TRAINING_SOURCE=""))
        from data06.collect_retraining import pinned
        self.original_pinned = pinned
        self.enterContext(patch("data06.collect_retraining.pinned", side_effect=self.parquet))
        self.writer = self.enterContext(self.log.open("ab"))
        self.append(b'{"unfinished":')

    def parquet(self, plan, name):
        self.assertEqual(plan["tables"][name]["version"], self.fixture.plan["tables"][name]["version"])
        return self.original_pinned(dict(plan, tables=self.fixture.plan["tables"]), name)

    def append(self, content):
        self.writer.write(content)
        self.writer.flush()

    def publish(self, start):
        self.config.write_text(json.dumps(dict(replay_run_id=self.run, start=start, auto_plan=True)))
        fetch = self.fixture.audits.__getitem__
        exporter._collect(self.root, self.run, str(self.config), fetch)
        exporter._publish(self.root, self.run, fetch)

    def test_live_month_no_summary(self):
        self.publish("2019-11-01T00:00:00Z")
        target = self.root / "exports" / self.run
        result = json.loads((target / "data.json").read_bytes())
        self.assertEqual(len(result["cutoffs"]), 3)
        self.assertFalse(self.writer.closed)
        self.assertFalse(self.log.with_name("summary.json").exists())
        self.assertTrue((target / "data.json.sha256").is_file())

    def test_wrong_start_fails_before_collection(self):
        with self.assertRaises(ValueError):
            self.publish("2019-11-26T23:51:00Z")
        self.assertFalse((self.root / "input" / self.run / "collection.json").exists())
