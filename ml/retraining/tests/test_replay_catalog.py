"""Offline demo material assembly. All service, replay and model objects are fixtures."""
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from ml.retraining.tests import test_replay_materials as fixtures


BUY, REC = "conversion_model", "rec_model"
TIMES = [f"2019-11-27T{h}:00:00Z" for h in ("00", "06", "12")]


def encoded(data):
    return json.dumps(data).encode()


class CatalogTests(unittest.TestCase):
    def setUp(self):
        from ml.retraining import replay_catalog as catalog
        self.catalog = catalog
        f = fixtures.MaterialsTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        self.root = f.path
        self.enterContext(patch.dict(os.environ, MODEL_BUCKET="models", MODEL_VERSION_API="http://service"))
        self.inputs = {}
        for cutoff in TIMES:
            self._inputs(cutoff)
        self.records = {"replay_run_id": "new", "cutoffs": self.inputs, "verified_hashes": {}}
        self.policy = {"replay_run_id": "new", "verified_hashes": {},
                       "publication": {BUY: {"deploy_version": "conversion-2026.01.01-1", "feature_version": "a"},
                                       REC: {"deploy_version": "rec-2026.01.01-1", "feature_version": "b",
                                             "policy": {"recommendation_limit": 10}}},
                       "ready_at_utc": "2019-11-01T00:00:00Z", "relations": {"r1": {
                           "ready_at_utc": "2019-11-01T00:00:00Z", "data_cutoff_utc": "2019-11-01T00:00:00Z"}},
                       "cutoffs": {t: {"candidate_relation_ready_at_utc": t,
                                       "probes": {m: t[11:13]+"/"+m+".json" for m in (BUY, REC)}} for t in TIMES}}
        for k, v in f.files.items():
            if k.startswith(("baselines/current", "baselines/recommendation")):
                continue
            ml = k.startswith(("relations/", "baselines/")) or k.endswith("_model.json")
            (self.policy if ml else self.records)["verified_hashes"][k] = v
        self.live = {}
        self.pointer = {}
        self.ranker = b"first"
        self.buy()
        self.rec()
        self.enterContext(patch.object(catalog, "read_live", side_effect=lambda s, m: self.live[m]))
        from ml.retraining import replay_baselines as assets
        self.enterContext(patch.object(assets, "_pointer", side_effect=lambda s, m: self.pointer[m]))
        self.enterContext(patch("ml.trial_registry.object_bytes", side_effect=self.component))
        self.enterContext(patch("ml.trial_registry.read_trial", return_value=object()))
        self.enterContext(patch("ml.retraining.service_validation.ServiceValidation.measure",
                                return_value={"requests": 1, "scored_rows": 1, "score_sha256": "4"*64}))
        self.timing = self.enterContext(patch.object(catalog, "_training_end", return_value="2019-11-19T00:00:00Z"))

    def _inputs(self, cutoff):
        h = cutoff[11:13]
        self.inputs[cutoff] = {"run_id": "run-"+h, "audit_attempt": 1,
                               "interest_batches": [{"cutoff_utc": "2019-11-01T00:00:00Z",
                                                     "available_at_utc": "2019-11-01T00:00:00Z", "seed_input": True}]}
        for m in (BUY, REC):
            req = dict(source="replay", page="detail", user_id="1", pending=False, replay_run_id="new",
                       replay_at=cutoff, replay_status="replaying", current_product_id=1,
                       last_action_position=dict(run_id="new", partition=1, offset=1))
            self.f.add(h+"/"+m+".json", json.dumps(dict(model=m, feature_version="a" if m == BUY else "b",
                                                        run_id="run-"+h, post_switch_request=req)))
        for stem in (h+"/purchase", "evaluation"):
            meta = dict(source="replay", sample=dict(version="sample", basis_points=200, user_list_sha256="5"*64),
                        replay_run_id="new", snapshot_id=stem, delta_versions={"table": 1},
                        observation_start_utc="2019-11-01T00:00:00Z",
                        complete_before_utc=cutoff if stem != "evaluation" else "2019-12-01T00:00:00Z")
            self.f.add(stem+"/snapshot/snapshot.json", json.dumps(meta))

    def buy(self, version="conversion-2025.12.01-1", calibration=None):
        model = json.dumps({"name": version})
        self._service(BUY, version, {"model_json": model, "calibration": calibration}, {"input_version": "a"})
        self.live[BUY].update(model_sha256=sha256(model.encode()).hexdigest(), calibration=calibration)

    def component(self, s3, bucket, key):
        return (self.selection if key.endswith("serving-selection.json") else self.ranker), None

    def rec(self, version="rec-2025.12.01-1", relation="r1"):
        digest = sha256(self.ranker).hexdigest()
        settings = {"retriever_version": relation, "feature_schema_version": "b", "ranker_version": digest}
        self.selection = encoded({"mode": "rules" if self.ranker == b"second" else "hybrid", "rec_model_version": version})
        checks = {"ranker.txt": digest, "serving-selection.json": sha256(self.selection).hexdigest()}
        self._service(REC, version, {"checksums": checks, "settings": settings,
                                     "relation": {"retriever_version": relation}}, settings)
        self.live[REC].update(retriever_version=relation, ranker_sha256=digest)

    def _service(self, model, version, bundle, settings):
        live = dict(version=version, bundle_sha256=sha256(encoded(bundle)).hexdigest(), bundle_key=version+"/bundle")
        self.live[model] = live
        self.pointer[model] = ({model+"_version": version, "settings": settings,
                                "bundle_key": live["bundle_key"], "bundle_sha256": live["bundle_sha256"]}, bundle)

    def ref(self, name, value):
        target = self.root / name
        target.write_bytes(encoded(value))
        return {"path": str(target), "sha256": sha256(target.read_bytes()).hexdigest()}

    def provider(self):
        return self.catalog.ReplayCatalog(self.root, self.ref("data.json", self.records),
                                          self.ref("policy.json", self.policy), object())

    def refresh(self, i):
        return self.provider()("new", TIMES[i], self.live)

    def test_keep_switch_and_rollback_resolve_live_bytes_independently(self):
        first = self.refresh(0)
        old = first[BUY]["baseline_sha256"]["current"]
        self.buy("conversion-2026.01.01-1", {"a": 2})
        second = self.refresh(1)
        self.assertIn("calibration", second[BUY]["baseline_models"]["current"])
        self.assertNotEqual(second[BUY]["baseline_sha256"]["current"]["model"], old["model"])
        self.assertEqual(first[REC]["current_bundle"], second[REC]["current_bundle"])
        self.buy()
        self.ranker = b"second"
        self.rec("rec-2026.01.01-2")
        third = self.refresh(2)
        self.assertEqual(third[BUY]["baseline_sha256"]["current"], old)
        self.assertEqual(third[REC]["current_bundle"]["ranker"]["sha256"], sha256(self.ranker).hexdigest())
        self.assertEqual(third[REC]["current_bundle"]["mode"], "rules")
        self.assertEqual(third[REC]["publication"]["deploy_version"], "rec-2026.01.01-3")
        self.assertEqual(third[BUY]["training"]["validation_period_utc"], ["2019-11-21T12:00:00Z", TIMES[2]])
        for t, plan in zip(TIMES, (first, second, third)):
            manifest = self.catalog.read_catalog(self.root, "new", t)
            self.assertEqual(plan["run_id"], manifest["settings"]["cutoffs"][t]["run_id"])
            self.assertIn("baselines/cart/rates.json", manifest["verified_hashes"])
            self.assertIn("baselines/lightgbm/preprocessor.json", manifest["verified_hashes"])
        self.assertEqual(len(manifest["settings"]["cutoffs"]), 3)
        self.assertEqual(self.refresh(2), third)
        self.assertEqual(self.timing.call_count, 3)

    def test_wait_for_missing_and_refuse_out_of_order(self):
        self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[0]))
        self.assertIsNone(self.refresh(1))
        self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[1]))

    def test_stale_service_cannot_rewrite_previous_cutoff(self):
        self.refresh(0)
        self.buy("conversion-2026.01.01-1")
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_no_manual_or_unrelated_model_can_enter_next_cutoff(self):
        self.refresh(0)
        self.buy("conversion-2026.02.01-1")
        with self.assertRaises(ValueError):
            self.refresh(1)

    def test_refuse_wrong_source_or_checksum(self):
        for name in ("evaluation/confirmations.jsonl", "baselines/cart/rates.json",
                     "00/rec_model.json", "relations/r1/neighbors.json"):
            with self.subTest(name=name):
                (self.root / name).write_bytes(b"bad")
                with self.assertRaises(ValueError):
                    self.refresh(0)
                self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[0]))
                (self.root / name).write_bytes(b"fixture")
                if name.startswith("00/"):
                    self._inputs(TIMES[0])

    def test_data_inventory_cannot_override_ml(self):
        self.records["verified_hashes"].update(self.policy["verified_hashes"])
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_reject_other_replay(self):
        self.records["replay_run_id"] = "other"
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_reject_tampered_manifest_and_model_bytes(self):
        plan = self.refresh(0)
        target = Path(plan[REC]["current_bundle"]["ranker"]["path"])
        target.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_unknown_relation_has_no_fallback(self):
        self.refresh(0)
        self.ranker = b"second"
        self.rec("rec-2026.01.01-1", "r2")
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.refresh(1)
        self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[1]))

    def test_racing_switch_does_not_publish(self):
        self.timing.side_effect = lambda *args: self.buy("conversion-2026.01.01-1") or "2019-11-19T00:00:00Z"
        from copy import deepcopy
        with self.assertRaises(ValueError):
            self.provider()("new", TIMES[0], deepcopy(self.live))
        self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[0]))

    def fixed_reader(self, cutoff):
        from ml.retraining.replay_materials import ReplayMaterials
        path = Path(os.environ["ML_REPLAY_MATERIALS_PATH"])
        marker = Path(os.environ["ML_REPLAY_MATERIALS_SHA256_PATH"])
        hour = cutoff[11:13]
        path = path.parent.parent / hour / path.name
        marker = marker.parent.parent / hour / marker.name
        if not marker.exists():
            return None
        raw = path.read_bytes()
        self.assertEqual(marker.read_bytes(), (sha256(raw).hexdigest() + "\n").encode())
        data = json.loads(raw)
        self.assertEqual(set(data), {"export_root", "verified_hashes", "settings"})
        plan = ReplayMaterials(data["export_root"], data["verified_hashes"], data["settings"])
        return plan("new", cutoff, self.live)

    def fixed_run(self, index):
        from types import SimpleNamespace
        with patch.object(self.catalog, "due_cutoff", return_value=True):
            return self.provider().refresh(None, SimpleNamespace(run="new"), TIMES[index])

    def test_fixed_paths_three_cutoffs_switch_after_first_then_rollback(self):
        root = self.root / "_ml/new"
        from ml.retraining.replay_handoff import handoff_paths
        pair = handoff_paths(self.root, "new")
        self.assertEqual(Path(pair["ML_REPLAY_MATERIALS_PATH"]), root / "00/materials.json")
        self.enterContext(patch.dict(os.environ, pair))
        first = self.fixed_run(0)
        original = (root / "00/materials.json").read_bytes()
        self.assertEqual(first, self.fixed_reader(TIMES[0]))
        self.assertIsNone(self.fixed_reader(TIMES[1]))
        self.ranker = b"second"
        self.rec("rec-2026.01.01-1")
        self.assertIsNone(self.fixed_reader(TIMES[1]))
        second = self.fixed_run(1)
        self.assertEqual(second, self.fixed_reader(TIMES[1]))
        self.assertEqual(second[REC]["current_bundle"]["version"], "rec-2026.01.01-1")
        self.assertEqual(second[REC]["current_bundle"]["ranker"]["sha256"], sha256(b"second").hexdigest())
        self.assertIsNone(self.fixed_reader(TIMES[2]))
        self.ranker = b"first"
        self.rec()
        third = self.fixed_run(2)
        self.assertEqual(third, self.fixed_reader(TIMES[2]))
        self.assertEqual(third[REC]["current_bundle"], first[REC]["current_bundle"])
        self.assertEqual([x["run_id"] for x in (first, second, third)], ["run-00", "run-06", "run-12"])
        self.assertEqual((root / "00/materials.json").read_bytes(), original)

    def test_fixed_manifest_is_not_replaced_if_modified(self):
        self.fixed_run(0)
        path = self.root / "_ml/new/00/materials.json"
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.fixed_run(1)
        self.assertEqual(path.read_bytes(), b"changed")

    def test_retry_interrupted_publication_preserves_prior_cutoff(self):
        from ml.retraining.replay_handoff import _publish
        self.fixed_run(0)
        first = self.root / "_ml/new/00/materials.json"
        original = first.read_bytes()
        marker = self.root / "_ml/new/06/materials.json.sha256"
        rename = Path.rename

        def interrupt(source, target):
            if Path(target) == marker.parent:
                raise OSError("interrupted")
            return rename(source, target)

        with patch.object(Path, "rename", interrupt), self.assertRaisesRegex(OSError, "interrupted"):
            self.fixed_run(1)
        self.assertFalse(marker.parent.exists())
        self.fixed_run(1)
        self.assertEqual(marker.read_bytes(), (sha256(marker.with_suffix("").read_bytes()).hexdigest()+"\n").encode())
        with self.assertRaisesRegex(ValueError, "replace"):
            _publish(self.root, "new", TIMES[0], json.loads(original))
        self.assertEqual(first.read_bytes(), original)

    def test_unpublished_cutoff_does_not_use_an_earlier_catalog(self):
        from ml.retraining.replay_handoff import handoff_paths
        self.fixed_run(0)
        body = self.catalog.read_catalog(self.root, "new", TIMES[0])
        self.assertEqual(set(body["settings"]["cutoffs"]), {TIMES[0]})
        self.assertIsNone(self.catalog.published_plan(self.root)("new", TIMES[1], self.live))
        self.assertIsNone(self.catalog.read_catalog(self.root, "other", TIMES[0]))
        with self.assertRaises(ValueError):
            handoff_paths(self.root, "../other")

    def test_worker_gate_rechecked_before_releasing_both_files(self):
        from types import SimpleNamespace
        schedule = SimpleNamespace(run="new")
        with patch.object(self.catalog, "due_cutoff", side_effect=[False, True, False, True, True, True]):
            self.assertIsNone(self.provider().refresh(None, schedule, TIMES[0]))
            self.assertIsNone(self.provider().refresh(None, schedule, TIMES[0]))
            self.assertIsNone(self.catalog.read_catalog(self.root, "new", TIMES[0]))
            result = self.provider().refresh(None, schedule, TIMES[0])
        self.assertEqual(result, self.catalog.published_plan(self.root)("new", TIMES[0], self.live))

    def test_incomplete_or_malformed_sidecar_does_not_start(self):
        self.refresh(0)
        marker = self.root / "_ml/new/00/materials.json.sha256"
        marker.unlink()
        self.assertIsNone(self.catalog.published_plan(self.root)("new", TIMES[0], self.live))
        for raw in (b"f"*64 + b"\n", b"bad", b"f"*64 + b"\r\n"):
            marker.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.catalog.published_plan(self.root)("new", TIMES[0], self.live)

    def test_reference_corruption_stops_the_reader(self):
        self.refresh(0)
        marker = self.root / "_ml/new/00/materials.json.sha256"
        path = marker.with_suffix("")
        self.assertEqual(marker.read_bytes(), (sha256(path.read_bytes()).hexdigest() + "\n").encode())
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.catalog.published_plan(self.root)("new", TIMES[0], self.live)

    def test_changed_policy_and_invalid_relative_paths(self):
        self.refresh(0)
        self.policy["ready_at_utc"] = TIMES[0]
        with self.assertRaises(ValueError):
            self.refresh(1)
        self.records["verified_hashes"]["../escape"] = "f"*64
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_missing_data_is_a_wait_and_not_a_training_request(self):
        from ml.retraining import scheduled_replay
        self.assertIsNone(self.catalog.ReplayCatalog(self.root, None, None, None)("new", TIMES[0], self.live))
        with patch.object(scheduled_replay, "due_cutoff", return_value=True), \
                patch.object(scheduled_replay, "read_live", return_value={}), \
                patch.object(scheduled_replay, "_publish") as publish:
            from types import SimpleNamespace
            self.assertIsNone(scheduled_replay.generate_demo_incoming(
                None, SimpleNamespace(run="new"), TIMES[0], None, self.catalog.published_plan(self.root)))
            publish.assert_not_called()

    def test_new_ranker_imports_its_own_relation_and_can_roll_back(self):
        from ml.retraining import replay_baselines

        pin = replay_baselines._pin

        def guarded_pin(target, raw):
            if not target.is_relative_to(self.root / "_ml"):
                raise PermissionError("Read-only replay export: " + str(target))
            pin(target, raw)

        self.enterContext(patch.object(replay_baselines, "_pin", guarded_pin))
        first = self.fixed_run(0)
        initial = first[REC]["relations"]["r1"]["neighbors"]
        self.assertEqual(Path(initial["path"]), self.root / "relations/r1/neighbors.json")
        self.ranker = b"next"
        self.rec("rec-2026.01.01-1", "r2")
        out = self.f.root / "run-00/rec_model/relations"
        folder = out / "export"
        folder.mkdir(parents=True)
        files = {"neighbors.json": b"{}", "item_neighbors.csv": b"csv", "manifest.json": b"m",
                 "export_report.json": b"g"}
        hashes = {}
        for name, raw in files.items():
            (folder/name).write_bytes(raw)
            hashes[name] = sha256(raw).hexdigest()
        (out/"result.json").write_bytes(encoded(dict(bundle="export", checksums=hashes, input_manifest_sha256="0"*64)))
        self.pointer[REC][1]["relation"].update(relation_csv_sha256=hashes["item_neighbors.csv"], data_cutoff_at=TIMES[0])
        manifest = dict(retriever_version="r2", checksums=hashes)
        with patch("ml.retraining.recommendation_relations.checked_export", return_value=(folder, manifest)):
            after = self.fixed_run(1)
        ref = after[REC]["relations"]["r2"]["neighbors"]
        self.assertEqual(ref["sha256"], hashes["neighbors.json"])
        self.assertEqual(Path(ref["path"]), self.root / "_ml/relations/r2/neighbors.json")
        self.assertFalse((self.root / "relations/r2").exists())
        self.assertEqual(self.fixed_run(1), after)
        self.ranker = b"first"
        self.rec()
        third = self.fixed_run(2)[REC]
        self.assertEqual(third["current_bundle"]["retriever_version"], "r1")
        self.assertEqual(third["relations"]["r1"]["neighbors"], initial)
        self.assertEqual(third["relations"]["r2"]["neighbors"], ref)

    def test_relation_requires_one_pinned_source_even_if_bytes_match(self):
        self.refresh(0)
        body = self.catalog.read_catalog(self.root, "new", TIMES[0])
        files = body["verified_hashes"]
        original = "relations/r1/neighbors.json"
        other = "_ml/" + original
        self.f.add(other, (self.root / original).read_text(encoding="utf8"))
        self.assertEqual(self.catalog._plan(body, "new", TIMES[0], self.live)[REC]
                         ["relations"]["r1"]["neighbors"]["path"], str(self.root / original))
        files[other] = files[original]
        with self.assertRaisesRegex(ValueError, "relation"):
            self.catalog._plan(body, "new", TIMES[0], self.live)
        del files[original], files[other]
        with self.assertRaises(ValueError):
            self.catalog._plan(body, "new", TIMES[0], self.live)

    def test_changed_ranker_or_wrong_runtime_must_not_pass(self):
        self.ranker = b"different"
        with self.assertRaises(ValueError):
            self.refresh(0)
        self.ranker = b"first"
        self.pointer[BUY][0]["bundle_sha256"] = "c"*64
        with self.assertRaises(ValueError):
            self.refresh(0)

    def test_reject_wrong_audit_and_reused_training_identity(self):
        self.inputs[TIMES[1]]["run_id"] = "run-00"
        self.refresh(0)
        with self.assertRaises(ValueError):
            self.refresh(1)
        self.inputs[TIMES[1]].update(run_id="run-06", audit_attempt=True)
        with self.assertRaises(ValueError):
            self.refresh(1)


class ContractTests(unittest.TestCase):
    def test_rankable_group_timing_reuses_worker_without_training(self):
        from ml.retraining.tests.test_recommendation_inputs import FrozenInputTests
        from ml.retraining.replay_catalog import _training_end
        from ml.retraining.steps import utc
        f = FrozenInputTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        with patch.dict(os.environ, ML_RETRAINING_OUTPUT_ROOT=str(f.root.resolve())):
            source = json.loads(encoded(f.spec))
            for ref in (source["events"], source["requests"], source["sample_manifest"],
                        source["relations"]["historical"]["neighbors"]):
                ref["path"] = str(f.root / ref["path"])
            measured = _training_end(source, f.context["cutoff_utc"], f.context)
            self.assertEqual(utc(measured), utc(f.spec["selection"]["last_training_event_utc"]))

    def test_service_without_relation_field_must_still_match_bundle(self):
        from ml.retraining import scheduled_replay as gate
        settings = {"retriever_version": "r1"}
        pointer = {"rec_model_version": "v", "bundle_sha256": "f"*64, "settings": settings, "bundle_key": "k"}
        bundle = dict(settings=settings, relation=dict(settings), checksums={"ranker.txt": "a"*64})
        api = {"rec_model_version": "v", "bundle_sha256": "f"*64}
        with patch.dict(os.environ, MODEL_VERSION_API="http://service"), \
                patch.object(gate, "_pointer", return_value=(pointer, bundle)), \
                patch("ml.retraining.service_validation.api_metadata", return_value=api):
            self.assertEqual(gate.read_live(None, REC)["retriever_version"], "r1")
            for bad in ({"retriever_version": "r2"}, {"is_fallback": True}, {"bundle_sha256": "b"*64}):
                with self.subTest(bad=bad), patch.dict(api, bad), self.assertRaises(ValueError):
                    gate.read_live(None, REC)
            bundle["relation"]["retriever_version"] = "r3"
            with self.assertRaises(ValueError):
                gate.read_live(None, REC)
