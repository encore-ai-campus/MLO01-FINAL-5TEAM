"""Exercise the scheduled handoff with synthetic replay identities only."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest

from ml.retraining.tests import test_replay_catalog as catalog


OLD = "nov-full-20261212"


class ReplaySourceTests(unittest.TestCase):
    def setUp(self):
        c = self.case = catalog.CatalogTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.records["training_replay_run_id"] = OLD
        name = "evaluation/snapshot/snapshot.json"
        meta = json.loads((c.root / name).read_bytes())
        self.pin(name, json.dumps(dict(meta, observation_start_utc="2019-11-26T23:50:00Z")))
        for t in catalog.TIMES:
            h = t[11:13]
            name = h + "/purchase/snapshot/snapshot.json"
            meta = json.loads((c.root / name).read_bytes())
            self.pin(name, json.dumps(dict(meta, replay_run_id=OLD, delta_versions={"table": 2})))
            for ext in ("events.parquet", "requests.review.jsonl"):
                self.pin(f"{h}/recommendation/{h}-evaluation-{ext}", "new-" + ext)
            c.inputs[t]["evaluation_interest_batches"] = deepcopy(c.inputs[t]["interest_batches"])

    def pin(self, name, body):
        p = self.case.root / name
        p.write_bytes(body.encode())
        self.case.records["verified_hashes"][name] = sha256(p.read_bytes()).hexdigest()

    def test_separate_three_cutoffs(self):
        for i, t in enumerate(catalog.TIMES):
            part = self.case.refresh(i)
            buy, rec = part[catalog.BUY], part[catalog.REC]
            self.assertEqual(rec["selection"]["replay_run_id"], OLD)
            self.assertEqual(rec["selection"]["delta_versions"], {"table": 2})
            self.assertEqual(rec["replay_sources"], buy["replay_sources"])
            self.assertEqual(rec["replay_sources"]["evaluation_replay_run_id"], "new")
            self.assertEqual(rec["replay_sources"]["evaluation_delta_versions"], {"table": 1})
            self.assertEqual(Path(rec["evaluation_source"]["events"]["path"]).name,
                             t[11:13] + "-evaluation-events.parquet")
            self.assertNotEqual(rec["requests"], rec["evaluation_source"]["requests"])

    def test_claim_tracks_new_replay_and_checks_original_training_id(self):
        from ml.retraining.steps import replay_identity

        rec = self.case.refresh(0)[catalog.REC]
        ctx = dict(mode="demo", trigger="scheduled", cutoff_utc=catalog.TIMES[0],
                   replay_run_id="new", replay_sources=rec["replay_sources"])
        self.assertEqual(replay_identity(ctx, rec["selection"]), "new")
        for wrong in ("new", "unknown"):
            with self.assertRaises(ValueError):
                replay_identity(ctx, dict(rec["selection"], replay_run_id=wrong))
        with self.assertRaises(ValueError):
            replay_identity(dict(ctx, replay_run_id="other"), rec["selection"])

    def test_missing_evaluation_events(self):
        self.case.records["verified_hashes"].pop("00/recommendation/00-evaluation-events.parquet")
        with self.assertRaisesRegex(ValueError, "evaluation|export"):
            self.case.refresh(0)

    def test_reject_different_evaluation_start(self):
        name = "evaluation/snapshot/snapshot.json"
        meta = json.loads((self.case.root / name).read_bytes())
        self.pin(name, json.dumps(dict(meta, observation_start_utc="2019-11-26T23:49:59Z")))
        with self.assertRaisesRegex(ValueError, "evaluation export"):
            self.case.refresh(0)

    def test_reject_mislabelled_archive(self):
        self.case.records["training_replay_run_id"] = "other"
        with self.assertRaisesRegex(ValueError, "training replay"):
            self.case.refresh(0)

    def test_each_timeline_uses_its_own_event_offsets(self):
        from types import SimpleNamespace
        from ml.retraining.replay_sources import event_stream, request_stream

        spec = self.case.refresh(0)[catalog.REC]
        context = spec["binding"] = dict(cutoff_utc=catalog.TIMES[0])
        active = spec["evaluation_source"]
        records = {}
        for source, run, split, hour in ((spec, OLD, "validation", "26T23"), (active, "new", "evaluation", "27T06")):
            clock = "2019-11-" + hour + ":00:00Z"
            records[source["events"]["path"]] = [dict(replay_run_id=run, event_time_utc=clock)]
            records[source["requests"]["path"]] = [dict(replay_run_id=run, read_at_utc=clock,
                split=split, truth_final_at_utc=clock, visible_event_count=1)]
        reader = SimpleNamespace(spec=spec, records=lambda ref: records[ref["path"]])
        records[spec["events"]["path"]].append(dict(replay_run_id=OLD, event_time_utc=catalog.TIMES[0]))
        self.assertEqual([r["replay_run_id"] for r in event_stream(reader, context, False)], [OLD])
        self.assertEqual([r["replay_run_id"] for r in event_stream(reader, context, True)], ["new"])
        self.assertEqual([r["split"] for r in request_stream(reader)], ["validation", "evaluation"])
        row = records[active["requests"]["path"]][0]
        for key, value in (("replay_run_id", OLD), ("split", "training"), ("fixture_only", True),
                           ("truth_final_at_utc", "2019-11-28T00:00:00Z")):
            prior = row.copy()
            row[key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                list(request_stream(reader))
            row.clear()
            row.update(prior)

    def test_evaluation_clock_and_source(self):
        from types import SimpleNamespace
        from ml.retraining.replay_sources import event_stream

        spec = self.case.refresh(0)[catalog.REC]
        ctx = dict(cutoff_utc=catalog.TIMES[0])
        event = dict(replay_run_id="new", event_time_utc="2019-11-26T23:50:00Z")
        reader = SimpleNamespace(spec=spec, records=lambda ref: [event])
        self.assertEqual(list(event_stream(reader, ctx, True)), [event])
        for time in ("2019-11-26T23:49:59Z", "2019-12-01T00:00:00Z"):
            event["event_time_utc"] = time
            with self.subTest(time=time), self.assertRaises(ValueError):
                list(event_stream(reader, ctx, True))
        event["event_time_utc"] = "2019-11-26T23:50:00Z"
        del event["replay_run_id"]
        with self.assertRaises(ValueError):
            list(event_stream(reader, ctx, True))

    def test_split_not_available_to_other_runs(self):
        from ml.retraining.replay_sources import development

        rec = self.case.refresh(0)[catalog.REC]
        ctx = dict(mode="demo", cutoff_utc=catalog.TIMES[0], replay_run_id="new",
                   replay_sources=rec["replay_sources"])
        for changes in (dict(mode="real"), dict(trigger="performance_drop"),
                        dict(cutoff_utc="2019-11-27T18:00:00Z"), dict(replay_run_id=OLD),
                        dict(replay_sources=dict(rec["replay_sources"], data_sha256=1))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                development(dict(ctx, **changes))
