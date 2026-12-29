"""Scheduled input production, including the unchanged replay consumer. No live services."""
import copy
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ml.conversion_model.data_prep.team_data import load_samples
from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining.tests import test_cutoff_inputs
from mlops.replay_training import prepare_due


class ScheduledInputsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_cutoff_inputs.CutoffInputsTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.enterContext(patch.dict(os.environ, MODEL_BUCKET="fixture", ML_REQUIRE_CUTOFF_MANIFESTS="1"))
        req, src, self.objects = self.fixture.request(raw=True)
        self.req = req
        self.plan = {k: req[k] for k in ("run_id", "previous_cutoff_utc", "audit_attempt")}
        for model, settings in req["models"].items():
            self.plan[model] = {**src[model], **settings}
        self.buy = self.plan["conversion_model"]
        self.rec = self.plan["rec_model"]
        self.meta = Path(self.buy["worker_inputs"]["snapshot"]) / "snapshot.json"
        sample = load_samples(Path(self.buy["worker_inputs"]["samples"]["path"]))[200]
        write_json(self.meta, dict(read_json(self.meta), source="replay", replay_run_id=req["replay_run_id"],
                                   sample=sample.identity()))
        self.buy["export_sha256"]["snapshot.json"] = digest(self.meta)
        self.root = self.fixture.output
        self.folder = self.root / req["run_id"] / "incoming"

    def generate(self):
        from ml.retraining.scheduled_inputs import generate_incoming
        return generate_incoming(self.req["replay_run_id"], self.req["cutoff_utc"], self.plan, self.objects, "fixture")

    def refuse(self):
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse((self.folder / "common-request.json").exists())
        self.assertFalse((self.folder.parent / "inputs").exists())
        self.fixture.train.assert_not_called()

    def test_existing_consumer_and_repeat(self):
        before = copy.deepcopy((self.plan, self.objects.objects))
        refs = self.generate()
        self.assertEqual(before, (self.plan, self.objects.objects))
        self.assertEqual(set(refs), {"common-request.json", "sources.json"})
        for name, ref in refs.items():
            path = self.folder / name
            self.assertEqual(ref, {"path": str(path), "sha256": digest(path)})
            self.assertNotIn(b"\r", path.read_bytes())
        common = read_json(self.folder / "common-request.json")
        self.assertEqual(common, dict(self.req, trigger="scheduled", evaluation_mode="replay"))
        ready = prepare_due(self.req["replay_run_id"], self.req["cutoff_utc"], self.objects)
        self.assertEqual(set(ready["input_manifests"]), {"conversion_model", "rec_model"})
        check = Path(ready["input_check"]["path"])
        state = (check.stat().st_mtime_ns, digest(check))
        self.assertEqual(refs, self.generate())
        self.assertEqual(state, (check.stat().st_mtime_ns, digest(check)))
        self.fixture.train.assert_not_called()

    def test_bad_audit(self):
        key, = self.objects.objects
        row = json.loads(self.objects.objects[key])
        self.objects.objects[key] = json.dumps(dict(row, downstream_allowed=False)).encode()
        self.refuse()

    def test_no_cross_replay(self):
        self.req["replay_run_id"] = "new-replay"
        self.refuse()

    def test_changed_snapshot(self):
        self.buy["export_sha256"]["snapshot.json"] = "0" * 64
        self.refuse()

    def test_recommendation_binding(self):
        self.rec["selection"]["snapshot_id"] = "wrong"
        self.refuse()

    def test_changed_recommendation(self):
        self.rec["requests"]["sha256"] = "0" * 64
        self.refuse()

    def test_current_model(self):
        self.rec["current_version"] = "another"
        self.refuse()

    def test_missing_model_or_override(self):
        self.rec["binding"] = {}
        self.refuse()
        del self.plan["rec_model"]
        self.refuse()

    def test_cutoff_interval(self):
        self.plan["previous_cutoff_utc"] = self.req["cutoff_utc"]
        self.refuse()

    def test_period(self):
        self.buy["evaluation_period_utc"][0] = "2019-10-26T23:59:59Z"
        self.refuse()

    def test_unknown_path(self):
        self.plan["run_id"] = "../bad"
        self.refuse()

    def test_existing_record(self):
        inputs = self.folder.parent / "inputs"
        inputs.mkdir(parents=True)
        record = inputs / "check.json"
        record.write_bytes(b"{}\n")
        with self.assertRaises(ValueError):
            self.generate()
        self.assertEqual(record.read_bytes(), b"{}\n")
        self.assertFalse(self.folder.exists())

    def test_other_owner(self):
        other = self.root / "prior" / "incoming"
        other.mkdir(parents=True)
        write_json(other / "common-request.json", dict(self.req, run_id="prior"))
        self.refuse()

    def test_partial_or_changed_pair(self):
        self.folder.mkdir(parents=True)
        source = self.folder / "sources.json"
        source.write_bytes(b"{}\n")
        self.refuse()
        self.assertEqual(source.read_bytes(), b"{}\n")

    def test_changed_retry(self):
        self.generate()
        old = {f: f.read_bytes() for f in self.folder.glob("*.json")}
        self.buy["publication"]["deploy_version"] = "conversion-2026.12.31-99"
        with self.assertRaises(ValueError):
            self.generate()
        self.assertEqual(old, {f: f.read_bytes() for f in self.folder.glob("*.json")})

    def test_missing_purchase_truth(self):
        del self.buy["worker_inputs"]["team_labels"]
        self.refuse()

    def test_missing_requests(self):
        del self.rec["requests"]
        self.refuse()

    def test_no_future_validation(self):
        self.buy["training"]["validation_period_utc"][1] = "2019-10-27T01:00:00Z"
        self.refuse()

    def test_separate_monthly_export_cannot_change_replay(self):
        from shutil import copytree
        extra = self.root / "monthly"
        copytree(self.meta.parent, extra)
        other = extra / self.meta.name
        write_json(other, dict(read_json(other), snapshot_id="other", replay_run_id="different"))
        self.buy["evaluation_snapshot"] = dict(self.buy["worker_inputs"], snapshot=str(extra), snapshot_id="other",
                                               export_sha256={**self.buy["export_sha256"], other.name: digest(other)})
        write_json(self.meta, dict(read_json(self.meta), complete_before_utc=self.req["cutoff_utc"]))
        self.buy["export_sha256"]["snapshot.json"] = digest(self.meta)
        with self.assertRaisesRegex(ValueError, "Incompatible purchase evaluation"):
            self.generate()
        self.assertFalse(self.folder.exists())

    def test_source_pin_failure_never_exposes_request(self):
        with patch("ml.retraining.recommendation_worker.pin", side_effect=OSError("storage unavailable")):
            with self.assertRaises(OSError):
                self.generate()
        self.assertFalse((self.folder / "common-request.json").exists())

    def test_hash_omission_rejected_before_pair_is_pinned(self):
        del self.rec["requests"]["sha256"]
        self.refuse()

    def test_short_purchase_window_rejected_before_pair_is_pinned(self):
        self.buy["evaluation_period_utc"][1] = "2019-10-29T00:00:00Z"
        self.refuse()

    def test_empty_reference_cannot_be_pinned(self):
        self.rec["events"] = {}
        self.refuse()
