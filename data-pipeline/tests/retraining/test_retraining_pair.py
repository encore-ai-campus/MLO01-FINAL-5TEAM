"""Old reviewed history and a new short replay through the data producer."""

import json
import unittest
from pathlib import Path

import pyarrow.parquet as pq

from data06.export_retraining import digest
from data06.prepare_retraining import TRAINING_RUN, prepare
from data06.split_retraining import plan_training
from ml.retraining.replay_handoff import _TIMES
from test_retraining_sources import write, make_sample, encode
import test_retraining_collection as fixtures


class Pair(unittest.TestCase):
    def setUp(self):
        f = fixtures.Collector("test_whole_chain")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f = f
        old = f.root / TRAINING_RUN
        self.old = old
        cuts, audits = {}, {}

        def add(name, value):
            if "/recommendation/" not in name:
                write(old / name, value)

        make_sample(TRAINING_RUN, add, audits, cuts, ([], []))
        for t, row in cuts.items():
            audit = json.loads(audits[row["audit_uri"]])
            audit["run_id"] = f.run + "-20191127" + t[11:13]
            uri = "s3://example/quality/{run_id}/{snapshot_id}/1.json".format(**audit)
            f.audits[uri] = encode(audit)
        write(
            old / "interest_batches.json",
            dict(
                replay_run_id=TRAINING_RUN, batches=cuts[_TIMES[0]]["interest_batches"]
            ),
        )
        events = [dict(r, replay_run_id=TRAINING_RUN) for r in f.events[:2]]
        write(old / "events.parquet", events)
        write(
            old / "reviewed.jsonl",
            b"".join(
                encode(
                    dict(
                        r,
                        replay_run_id=TRAINING_RUN,
                        truth_final_at_utc=r["read_at_utc"],
                        last_raw_session_event_utc=r["read_at_utc"],
                        eligible_purchase_ids=[],
                    )
                )
                for r in f.requests[:2]
            ),
        )
        self.env = dict(
            TRAINING_SOURCE=str(old),
            ML_QUALITY_BUCKET="example",
            TRAIN_RUN_TEMPLATE="{run}-{hour}",
        )
        f.plan.update(plan_training(self.env, f.run, f.audits.__getitem__))
        times = dict(
            first="2019-11-26T23:50:00Z",
            e0="2019-11-26T23:51:00Z",
            e1="2019-11-26T23:52:00Z",
        )
        for table in f.plan["tables"].values():
            p = Path(table["parquet"])
            rows = pq.read_table(p).to_pylist()
            for r in rows:
                if r["event_id"] not in times:
                    continue
                r["event_time_utc"] = times[r["event_id"]]
                if "input_time_utc" in r:
                    r["input_time_utc"] = r["event_time_utc"]
            write(p, rows)
            table["sha256"] = digest(p)
        path = Path(f.plan["responses"])
        replies = [json.loads(x) for x in path.read_bytes().splitlines()]
        for row in replies:
            if row["event_id"] in times:
                row["occurred_at"] = times[row["event_id"]]
                row["read_at_utc"] = row["occurred_at"]
        write(path, b"".join(map(encode, replies)))

    def test_dual(self):
        f = self.f
        f.gather()

        def export():
            return prepare(
                f.out, f.root / "work", f.root / "exports", f.run, f.audits.__getitem__
            )

        root = export()
        self.assertEqual(root, export())
        spec = json.loads((root / "data.json").read_bytes())
        self.assertEqual(spec["training_replay_run_id"], TRAINING_RUN)
        self.assertEqual(spec["replay_run_id"], f.run)
        for name, sha in spec["verified_hashes"].items():
            self.assertEqual(digest(root / name), sha)
        for t, cut in spec["cutoffs"].items():
            h = t[11:13]
            self.assertEqual(cut["run_id"], f.run + "-20191127" + h)
            self.assertTrue(cut["evaluation_interest_batches"])
            for label, run, splits in [
                ("", TRAINING_RUN, {"training", "validation"}),
                ("evaluation-", f.run, {"evaluation"}),
            ]:
                stem = f"{h}/recommendation/{h}-{label}"
                req = stem + "requests.review.jsonl"
                self.assertIn(req, spec["verified_hashes"])
                self.assertIn(stem + "events.parquet", spec["verified_hashes"])
                rows = [json.loads(b) for b in (root / req).read_bytes().splitlines()]
                self.assertEqual({r["split"] for r in rows}, splits)
                self.assertEqual({r["replay_run_id"] for r in rows}, {run})
                actions = pq.read_table(root / (stem + "events.parquet")).to_pylist()
                for row in rows:
                    self.assertEqual(
                        actions[row["visible_event_count"] - 1]["event_id"],
                        row["event_id"],
                    )

    def test_mutation(self):
        (self.old / "reviewed.jsonl").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Training input changed"):
            self.f.gather()

    def test_audit_versions(self):
        ref = self.f.plan["training_audits"][_TIMES[0]]
        self.f.audits[ref["uri"]] = encode(
            dict(
                json.loads(self.f.audits[ref["uri"]]),
                delta_versions={"silver_behavior": 99},
            )
        )
        with self.assertRaises(ValueError):
            plan_training(self.env, self.f.run, self.f.audits.__getitem__)

    def test_auto_plan(self):
        from data06.prepare_retraining import MONTH_END, SHORT_START

        env, build = self.f.auto_inputs()
        env.update(self.env)
        plan = json.loads(build().read_bytes())
        self.assertEqual(plan["start"], SHORT_START)
        self.assertEqual(set(plan["audits"]), {MONTH_END})
        self.assertEqual(set(plan["training_audits"]), set(_TIMES))
        self.assertEqual(plan["training_replay_run_id"], TRAINING_RUN)
        self.assertEqual(plan["training_sha256"], self.f.plan["training_sha256"])

    def test_missing_audit(self):
        ref = self.f.plan["training_audits"][_TIMES[1]]
        del self.f.audits[ref["uri"]]
        with self.assertRaises(KeyError):
            plan_training(self.env, self.f.run, self.f.audits.__getitem__)

    def test_foreign_event(self):
        p = self.old / "events.parquet"
        rows = pq.read_table(p).to_pylist()
        rows[0]["replay_run_id"] = self.f.run
        write(p, rows)
        self.f.plan.update(
            plan_training(self.env, self.f.run, self.f.audits.__getitem__)
        )
        with self.assertRaisesRegex(ValueError, "Foreign replay"):
            self.f.gather()

    def test_same_run(self):
        with self.assertRaises(ValueError):
            plan_training(self.env, TRAINING_RUN, self.f.audits.__getitem__)
