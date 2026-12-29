"""Read the established handoff tree without running an evaluation or a replay."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class MaterialsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, ML_RETRAINING_OUTPUT_ROOT=str(self.root),
                                     ML_TRAINING_GIT_COMMIT="f"*40, ML_CONVERSION_RUN_SPEC="", ML_RECOMMENDATION_INPUT_MANIFEST=""))
        self.cutoff = "2019-11-27T00:00:00Z"
        self.live = {"conversion_model": {"bundle_sha256": "a"*64, "version": "v1"},
                     "rec_model": {"bundle_sha256": "b"*64, "version": "v2", "retriever_version": "r1"}}
        self.files = {}
        self.path = self.root / "raw"
        self.settings = {"replay_run_id": "new", "cutoffs": {}}
        for stem in ("evaluation", "00/purchase", "06/purchase", "12/purchase"):
            for name in ("snapshot.json", "observations.jsonl", "truth.jsonl", "visits.jsonl"):
                self.add(stem + "/snapshot/" + name, json.dumps({"replay_run_id": "new", "snapshot_id": stem,
                         "complete_before_utc": "2019-11-27T" + stem[:2] + ":00:00Z"}))
            self.add(stem + "/team_labels.parquet")
            self.add(stem + "/confirmations.jsonl")
        for name in ("sample/manifest.json", "evaluation/quality-audit.json", "baselines/current/logistic.json",
                     "baselines/lightgbm/lightgbm.txt", "baselines/lightgbm/preprocessor.json",
                     "baselines/cart/rates.json", "baselines/recommendation/ranker.txt",
                     "relations/r1/neighbors.json"):
            self.add(name)
        for hour in ("00", "06", "12"):
            for suffix in ("events.parquet", "requests.review.jsonl"):
                self.add(f"{hour}/recommendation/{hour}-{suffix}")
            cutoff = f"2019-11-27T{hour}:00:00Z"
            self.settings["cutoffs"][cutoff] = {
                "run_id": "run-" + hour, "relations": {"r1": {"ready_at_utc": cutoff}}, "audit_attempt": 1, "training": {}, "interest_batches": [],
                "validation_start_utc": self.cutoff, "selection": {"snapshot_id": hour+"/purchase",
                    "replay_run_id": "new"}, "candidate_relation_ready_at_utc": cutoff,
                "publication": {"rec_model": {}, "conversion_model": {}},
                "baselines": {"conversion_model": {"a"*64: {"version": "v1", "service_validation": {}}},
                              "rec_model": {"b"*64: {"version": "v2", "service_validation": {},
                                  "retriever_version": "r1", "ready_at_utc": cutoff, "mode": "hybrid"}}}}

    def add(self, name, body="fixture"):
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body.encode())
        self.files[name] = sha256(body.encode()).hexdigest()

    def material(self):
        from ml.retraining.replay_materials import ReplayMaterials
        return ReplayMaterials(self.path, self.files, self.settings)("new", self.cutoff, self.live)

    def test_three_hours_use_their_own_files(self):
        for cutoff in self.settings["cutoffs"]:
            self.cutoff = cutoff
            plan = self.material()
            hour = cutoff[11:13]
            self.assertEqual(plan["rec_model"]["relations"]["r1"]["ready_at_utc"], cutoff)
            self.assertEqual(plan["conversion_model"]["code_version"], "f"*40)
            self.assertEqual(plan["rec_model"]["code_version"], "f"*40)
            self.assertEqual(plan["run_id"], "run-"+hour)
            self.assertEqual(plan["conversion_model"]["evaluation_snapshot"]["snapshot_id"], "evaluation")
            self.assertIn(hour+"-requests.", plan["rec_model"]["requests"]["path"])
            self.assertEqual(plan["conversion_model"]["worker_inputs"]["team_labels"]["sha256"],
                             self.files[hour+"/purchase/team_labels.parquet"])

    def test_missing_labels_do_not_fall_back_to_monthly_data(self):
        del self.files["00/purchase/team_labels.parquet"]
        with self.assertRaises(ValueError):
            self.material()

    def test_changed_snapshot_is_rejected(self):
        (self.path/"00/purchase/snapshot/snapshot.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.material()

    def test_another_replay_is_rejected(self):
        self.settings["replay_run_id"] = "historical"
        with self.assertRaises(ValueError):
            self.material()

    def test_wrong_monthly_replay_is_rejected(self):
        self.add("evaluation/snapshot/snapshot.json", '{"snapshot_id":"a","replay_run_id":"old"}')
        with self.assertRaises(ValueError):
            self.material()

    def test_unverified_service_change_is_rejected(self):
        self.live["rec_model"]["bundle_sha256"] = "c"*64
        with self.assertRaises(ValueError):
            self.material()

    def test_wrong_relation_is_rejected(self):
        self.live["rec_model"]["retriever_version"] = "new"
        with self.assertRaises(ValueError):
            self.material()

    def test_no_fourth_cutoff(self):
        self.cutoff = "2019-11-27T18:00:00Z"
        with self.assertRaises(ValueError):
            self.material()

    def test_cannot_redirect_baseline(self):
        self.settings["cutoffs"][self.cutoff]["baselines"]["conversion_model"]["a"*64]["folder"] = "../another"
        with self.assertRaises(ValueError):
            self.material()

    def test_no_implicit_code_when_runtime_unknown(self):
        del os.environ["ML_TRAINING_GIT_COMMIT"]
        with self.assertRaisesRegex(ValueError, "code_version"):
            self.material()
