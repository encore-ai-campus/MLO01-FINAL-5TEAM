"""Synthetic replay files, actual preflight adapters, no database, fitting or publication."""

from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining.cutoff_inputs import MODE, MODELS, prepare_cutoff_request, prepare_input_check
from ml.retraining.model_inputs import model_run_inputs
from ml.retraining.quality_inputs import load_quality_audit
from ml.retraining.recommendation_worker import create_worker
from ml.retraining.tests import test_conversion_worker, test_model_inputs


def ref(path):
    return {"path": str(path), "sha256": digest(path)}


class CutoffInputsTests(unittest.TestCase):
    projected = test_model_inputs.CommonModelInputTests.projected

    def setUp(self):
        case = test_conversion_worker.ConversionWorkerTest()
        # Extend only the synthetic fixture with both evaluation labels for either cutoff.
        fixture = test_conversion_worker.fixture

        def paired_snapshot(folder):
            sample = fixture(folder)
            for name in ("observations", "visits", "truth"):
                path = folder / f"{name}.jsonl"
                rows = path.read_text(encoding="utf8").splitlines()
                date = "2019-11-28" if "2019-11-27T" in rows[-1] else "2019-10-28"
                for idx in (2, 3):
                    row = rows[idx].replace("2019-10-01", date)
                    for key in ("session", "p", "e"):
                        row = row.replace(f'"{key}-{idx}"', f'"{key}-eval-{idx}"')
                    rows.append(row)
                path.write_bytes(("\n".join(rows) + "\n").encode())
            return sample

        with patch.object(test_conversion_worker, "fixture", paired_snapshot):
            case.setUp()
        self.addCleanup(case.doCleanups)
        self.root, self.targets = case.root, case.targets
        self.targets["T-RET-02"] = {"rec_purchase_requests": 1, "conversion_sessions_per_label": 1}
        self.enterContext(patch("ml.retraining.steps.load_targets", return_value=self.targets))
        self.output = self.root / "runs"
        self.enterContext(patch.dict(os.environ, {
            "ML_RETRAINING_OUTPUT_ROOT": str(self.output),
            "ML_RECOMMENDATION_INPUT_FACTORY": "ml.retraining.recommendation_inputs:create_inputs",
            "ML_CONVERSION_WORKER_FACTORY": "ml.retraining.conversion_worker:create_worker",
            "ML_CONVERSION_VISIT_CLOSE_BASIS": "deadline",
            "ML_CONVERSION_RUN_SPEC": str(self.root / "unused" / "purchase.json"),
            "ML_RECOMMENDATION_INPUT_MANIFEST": str(self.root / "unused" / "rec.json")}))
        self.worker = create_worker()
        self.purchase = case.spec
        # The conversion worker fixture replaces only the tree loader. Exercise the actual transformer.
        from ml.conversion_model.models.lightgbm.preprocessor import CATEGORIES, FLAGS, NUMERIC
        tree = self.purchase["baseline_models"]["lightgbm"]
        self.tree = case.tree.return_value = Mock()
        self.tree.feature_name.return_value = list(NUMERIC + FLAGS + CATEGORIES)
        state = Path(tree["preprocessor"])
        write_json(state, {"version": "purchase-preprocessor-v1", "numeric_order": list(NUMERIC + FLAGS),
                           "category_order": list(CATEGORIES), "price_median": 1, "price_missing_enabled": True,
                           "scales": {k: {"mean": 0, "divisor": 1} for k in NUMERIC},
                           "category_maps": {k: {} for k in CATEGORIES}})
        self.purchase["baseline_sha256"]["lightgbm"]["preprocessor"] = digest(state)
        self.source = case.request
        self.rec = {"selection": {}, "publication": {"deploy_version": "rec-2026.12.12-1",
                    "feature_version": "synthetic"}, "validation_start_utc": "2019-10-21T00:00:00Z"}
        test_model_inputs.CommonModelInputTests.add_recommendation_rows(self)
        # One version and one actual user set for both synthetic inputs.
        self.fit_files = {key: self.rec[key] for key in ("events", "requests")}
        self.add_evaluation({"rec_model": self.rec})
        users = self.root / "shared.txt"
        users.write_bytes(b"1\n2\nsynthetic-a\nsynthetic-b\n")
        sample = self.root / "shared.json"
        write_json(sample, {"version": case.request["sample_version"], "tiers": [{
            "basis_points": 200, "users": 4, "users_file": users.name, "user_list_sha256": digest(users)}]})
        self.rec["sample_manifest"] = ref(sample)
        self.rec["selection"].update(sample_user_list_sha256=digest(users), sample_bps=200)
        self.purchase["worker_inputs"] = {"snapshot": str(case.snapshot), "samples": ref(sample),
            "team_labels": ref(case.labels), "confirmations": ref(case.confirmations)}
        self.train = self.enterContext(patch("ml.retraining.conversion_trial.train_candidate",
                                             side_effect=AssertionError("No training")))
        self.enterContext(patch("ml.retraining.recommendation_worker.RecommendationWorker.train",
                                side_effect=AssertionError("No training")))

    def request(self, day=27, *, raw=False, month=10):
        source = self.source
        if (month, day) != (10, 27):
            self.add_evaluation({"rec_model": self.rec}, date=f"2019-{month:02d}-{day}")
        source.update(run_id=f"replay-{day}", cutoff_utc=f"2019-{month:02d}-{day}T00:00:00Z", audit_attempt=1)
        if day == 28:
            source["previous_cutoff_utc"] = f"2019-{month:02d}-27T00:00:00Z"
        source["evaluation_period_utc"] = [source["cutoff_utc"], f"2019-{month:02d}-{day+3}T00:00:00Z"]
        self.purchase["evaluation_period_utc"] = source["evaluation_period_utc"]
        self.audit = self.purchase["quality_audit"]
        self.audit["run_id"] = source["run_id"]
        self.audit["attempt"] = source["audit_attempt"]
        self.rec["binding"] = {k: source[k] for k in ("replay_run_id", "snapshot_id", "delta_versions",
                                                       "sample_version", "cutoff_utc", "current_version")}
        self.rec["selection"].update({k: source[k] for k in ("replay_run_id", "snapshot_id", "delta_versions",
                                                             "sample_version")})
        self.rec["evaluation_period_utc"] = [source["cutoff_utc"], f"2019-{month:02d}-{day}T06:00:00Z"]
        self.rec["current_bundle"] = {"version": source["current_version"], "mode": "rules",
                                      "retriever_version": "historical",
                                      "ready_at_utc": "2019-10-22T00:00:00Z"}
        self.rec["candidate_relation_ready_at_utc"] = f"2019-{month:02d}-{day}T00:05:00Z"
        fields = {"current_version", "code_version", "evaluation_period_utc"}
        common = {k: v for k, v in source.items() if k not in fields and k != "model"}
        common["models"] = {m: {k: source[k] for k in fields} for m in MODELS}
        common["models"]["rec_model"]["evaluation_period_utc"] = self.rec["evaluation_period_utc"]
        if raw:
            from ml.retraining.tests.test_cutoff_claims import ConditionalObjects
            objects = ConditionalObjects()
            key = ("fixture", f"quality/{common['run_id']}/{common['snapshot_id']}/1.json")
            objects.objects[key] = json.dumps(self.audit).encode()
            supplied = {m: {k: v for k, v in spec.items()
                            if k not in {"request", "quality_audit", "binding", "evaluation_period_utc"}}
                        for m, spec in zip(MODELS, (self.purchase, self.rec))}
            return common, supplied, objects
        common.update(input_mode=MODE, input_manifests={})
        for model, spec in zip(MODELS, (self.purchase, self.rec)):
            path = self.root / f"{model}-{day}.json"
            write_json(path, spec)
            common["input_manifests"][model] = ref(path)
        common["input_check"] = prepare_input_check(common, self.audit, self.targets, self.root / f"check-{day}.json")
        return common

    def test_required_mode_rejects_absent_envelope_before_opening_fixed_files(self):
        common, _, objects = self.request(raw=True)
        for value in ("1", "typo"):
            with patch.dict(os.environ, ML_REQUIRE_CUTOFF_MANIFESTS=value):
                self.assert_refused(common)
        with patch.dict(os.environ, ML_REQUIRE_CUTOFF_MANIFESTS="1"):
            built = self.request()
            for model in MODELS:
                context = model_run_inputs(self.projected(model, built), self.audit, self.targets)
                self.assertTrue(self.worker.training_input(context)["evaluation_counts"])
        with patch.dict(os.environ, ML_REQUIRE_CUTOFF_MANIFESTS="0"):
            self.assertEqual(load_quality_audit(objects, "fixture", common), self.audit)
            from ml.retraining.cutoff_inputs import per_cutoff
            self.assertFalse(per_cutoff(common))

    def short_source(self):
        common, sources, objects = self.request(raw=True)
        # Put recommendation first and keep its checksum valid despite an unreadable request.
        common["models"] = dict(reversed(common["models"].items()))
        path = self.root / "anonymous.jsonl"
        path.write_bytes(b'{"user_id":null}\n')
        sources["rec_model"]["requests"] = ref(path)
        conversion = sources["conversion_model"]
        metadata = Path(conversion["worker_inputs"]["snapshot"]) / "snapshot.json"
        write_json(metadata, {**read_json(metadata), "complete_before_utc": "2019-10-01T01:00:00Z"})
        conversion["export_sha256"][metadata.name] = digest(metadata)
        return common, sources, objects

    def test_short_range_blocks_automatic_preparation_and_direct_quality_before_requests(self):
        common, sources, objects = self.short_source()
        reason = "Insufficient replay coverage.*2019-10-01.*2019-10-30"
        with patch("ml.retraining.recommendation_inputs.FrozenRecommendationInputs.requests",
                   side_effect=AssertionError("Must not parse request rows")):
            with self.assertRaisesRegex(ValueError, reason):
                prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)
            folder = self.output / common["run_id"] / "inputs"
            direct = dict(common, input_mode=MODE, input_manifests={m: ref(folder / (m + ".json")) for m in MODELS})
            with self.assertRaisesRegex(ValueError, reason):
                load_quality_audit(objects, "fixture", direct)
            self.assertFalse((folder / "request.json").exists())
            self.assertFalse((folder / "check.json").exists())
        self.train.assert_not_called()

    def test_short_range_does_not_mask_changed_request_bytes(self):
        common, sources, objects = self.short_source()
        Path(sources["rec_model"]["requests"]["path"]).write_bytes(b"{}\n")
        with self.assertRaisesRegex(ValueError, "changed worker input|checksum"):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)

    def test_short_range_does_not_mask_changed_snapshot_bytes(self):
        common, sources, objects = self.short_source()
        folder = Path(sources["conversion_model"]["worker_inputs"]["snapshot"])
        (folder / "truth.jsonl").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "pinned snapshot"):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)

    def test_short_range_does_not_mask_changed_sample(self):
        common, sources, objects = self.short_source()
        (self.root / "shared.txt").write_bytes(b"1\n")
        with self.assertRaisesRegex(ValueError, "user count|checksum"):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)

    def test_exact_coverage_still_requires_a_successful_input_check(self):
        common = self.request()
        common.pop("input_check")
        path = Path(common["input_manifests"]["conversion_model"]["path"])
        spec = read_json(path)
        meta = Path(spec["worker_inputs"]["snapshot"]) / "snapshot.json"
        write_json(meta, {**read_json(meta), "complete_before_utc": spec["evaluation_period_utc"][1]})
        spec["export_sha256"][meta.name] = digest(meta)
        write_json(path, spec)
        common["input_manifests"]["conversion_model"] = ref(path)
        with self.assertRaisesRegex(ValueError, "absolute input path|input check"):
            load_quality_audit(Mock(), "unused", common)

    def test_short_range_does_not_mask_wrong_source_identity(self):
        common, sources, objects = self.short_source()
        purchase = sources["conversion_model"]
        meta = Path(purchase["worker_inputs"]["snapshot"]) / "snapshot.json"
        write_json(meta, {**read_json(meta), "snapshot_id": "unrelated"})
        purchase["export_sha256"][meta.name] = digest(meta)
        with self.assertRaisesRegex(ValueError, "Invalid replay snapshot"):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)

    def test_separate_evaluation_does_not_use_training_end_as_evaluation_coverage(self):
        common = self.request()
        common.pop("input_check")
        ref_key = common["input_manifests"]["conversion_model"]
        path = Path(ref_key["path"])
        spec = read_json(path)
        meta = Path(spec["worker_inputs"]["snapshot"]) / "snapshot.json"
        write_json(meta, {**read_json(meta), "complete_before_utc": common["cutoff_utc"]})
        spec["export_sha256"][meta.name] = digest(meta)
        spec["evaluation_snapshot"] = {"snapshot_id": "monthly"}
        write_json(path, spec)
        common["input_manifests"]["conversion_model"] = ref(path)
        with self.assertRaisesRegex(ValueError, "absolute input path|input check"):
            load_quality_audit(Mock(), "unused", common)

    def test_insufficient_truth_blocks_both_models_before_request(self):
        common, sources, objects = self.request(raw=True)
        for field in ("conversion_sessions_per_label", "rec_purchase_requests"):
            with self.subTest(field=field):
                targets = deepcopy(self.targets)
                targets["T-RET-02"][field] = 100
                with self.assertRaisesRegex(ValueError, field):
                    prepare_cutoff_request(common, sources, objects, "fixture", targets=targets)
                for file in ("check.json", "request.json"):
                    self.assertFalse((self.output / common["run_id"] / "inputs" / file).exists())
        self.train.assert_not_called()

    def test_counts_are_required_even_if_the_receipt_is_rehashed(self):
        common = self.request(day=28)
        receipt = read_json(Path(common["input_check"]["path"]))
        for model, key in (("conversion_model", "purchase_visits"), ("conversion_model", "nonpurchase_visits"),
                           ("rec_model", "requests_with_truth")):
            self.assertEqual(receipt["checks"][model]["evaluation_counts"][key], 1)
            for value in (0, True, 1.0, None):
                with self.subTest(model=model, key=key, value=value):
                    bad = deepcopy(receipt)
                    counts = bad["checks"][model]["evaluation_counts"]
                    if value is None:
                        del counts[key]
                    else:
                        counts[key] = value
                    path = self.root / "wrong-counts.json"
                    write_json(path, bad)
                    self.assert_refused({**common, "input_check": ref(path)})

    def test_no_purchase_truth_cannot_be_replaced_by_training_requests(self):
        common, sources, objects = self.request(raw=True)
        self.add_evaluation(sources, eligible_purchase_ids=[])
        with self.assertRaisesRegex(ValueError, "requests_with_truth=0"):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)
        self.assertFalse((self.output / common["run_id"] / "inputs/request.json").exists())

    def test_invalid_relation_size_blocks_purchase_before_preparation(self):
        common, sources, objects = self.request(raw=True)
        for field in ("cf_block_items", "cf_max_items", "cf_min_users", "neighbors_per_item"):
            for i, value in enumerate((0, -1, True, 1.5, "1", None)):
                with self.subTest(field=field, value=value):
                    bad = deepcopy(sources)
                    bad["rec_model"]["publication"]["policy"][field] = value
                    self.assert_no_release(common, bad, objects, field + str(i))

    def test_invalid_publication_blocks_both_before_writing_manifests(self):
        request, sources, objects = self.request(raw=True)
        for model, prefix in (("conversion_model", "conversion"), ("rec_model", "rec")):
            for index, (key, value) in enumerate((
                ("deploy_version", f"{prefix}-2026.02.30-1"),
                ("deploy_version", f"{prefix}-2026.02.29-1"),
                ("feature_version", "  "), ("feature_version", 1), ("feature_version", None),
            )):
                with self.subTest(model=model, field=key, value=value):
                    bad = deepcopy(sources)
                    bad[model]["publication"][key] = value
                    name = f"{model}-{index}"
                    self.assert_no_release(request, bad, objects, name)
                    self.assertFalse((self.output / name / request["run_id"] / "inputs").exists())
            sources[model]["publication"]["deploy_version"] = f"{prefix}-2028.02.29-1"
        built = prepare_cutoff_request(request, sources, objects, "fixture", targets=self.targets)
        self.assertIn("input_check", built)
        self.train.assert_not_called()

    def test_old_check_with_invalid_publication_blocks_both_even_with_matching_hashes(self):
        common = self.request()
        for model in MODELS:
            with self.subTest(model=model):
                bad = deepcopy(common)
                path = self.root / (model + "-invalid.json")
                spec = read_json(Path(common["input_manifests"][model]["path"]))
                spec["publication"]["feature_version"] = " "
                write_json(path, spec)
                bad["input_manifests"][model] = ref(path)
                check_path = Path(common["input_check"]["path"])
                check = read_json(check_path)
                check["input_manifests"] = bad["input_manifests"]
                check_path = self.root / (model + "-old-check.json")
                write_json(check_path, check)
                bad["input_check"] = ref(check_path)
                self.assert_refused(bad)
                self.train.assert_not_called()

    @patch.dict(os.environ, ML_REQUIRE_CUTOFF_MANIFESTS="1")
    def test_generate_and_consume_two_cutoffs_without_changing_settings(self):
        for day in (27, 28):
            request, supplied, objects = self.request(day, raw=True)
            before = deepcopy((request, supplied, objects.objects))
            built = prepare_cutoff_request(request, supplied, objects, "fixture", targets=self.targets)
            self.assertEqual((request, supplied, objects.objects), before)
            folder = self.output / request["run_id"] / "inputs"
            self.assertEqual(read_json(folder / "request.json"), built)
            self.assertEqual(ref(folder / "check.json"), built["input_check"])
            self.assertEqual(prepare_cutoff_request(request, supplied, objects, "fixture",
                                                    targets=self.targets), built)
            audit = load_quality_audit(objects, "fixture", built)
            for model in MODELS:
                reference = built["input_manifests"][model]
                self.assertEqual(reference, ref(folder / (model + ".json")))
                context = model_run_inputs(self.projected(model, built), audit, self.targets)
                selection = self.worker.training_input(context)
                key = "spec_sha256" if model == "conversion_model" else "input_manifest_sha256"
                self.assertEqual(selection[key], reference["sha256"])
                self.assertEqual(selection["replay_run_id"], request["replay_run_id"])
            self.assertTrue(all(b"\r" not in p.read_bytes() for p in folder.glob("*.json")))
        self.train.assert_not_called()

    def add_evaluation(self, supplied, date="2019-10-27", **overrides):
        """Synthetic held-out request with a visible view and a subsequent purchase."""
        rows = {}
        for key in ("events", "requests"):
            rows[key] = [json.loads(line) for line in Path(self.fit_files[key]["path"]).read_text().splitlines()]
        read = date + "T00:10:00Z"
        rows["events"].append({**rows["events"][-1], "event_id": "held-out", "session_id": "eval",
                               "raw_session_id": "eval", "event_time_utc": read, "source_row": len(rows["events"]),
                               "event_type": "view", "product_id": "40"})
        rows["requests"].append({**rows["requests"][-1], "split": "evaluation", "request_id": "ev",
                                 "session_id": "eval", "event_id": "held-out", "read_at_utc": read,
                                 "last_raw_session_event_utc": read, "truth_final_at_utc": date + "T00:11:00Z",
                                 "eligible_purchase_ids": ["41"], "visible_event_count": len(rows["events"]), **overrides})
        rows["events"].append({**rows["events"][-1], "event_id": "held-purchase", "event_type": "purchase",
                               "source_row": len(rows["events"]), "product_id": "41",
                               "event_time_utc": date + "T00:10:01Z"})
        for key, values in rows.items():
            path = self.root / (date + "-evaluation-" + key + ".jsonl")
            path.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in values))
            supplied["rec_model"][key] = ref(path)

    def test_reject_incomplete_current_bundle_before_either_model_can_start(self):
        common, sources, objects = self.request(raw=True)
        for name, current in (
            ("missing", None), ("version", {"version": "other"}), ("mode", {"mode": "other"}),
            ("relation", {"retriever_version": "unavailable"}),
            ("hybrid", {"mode": "hybrid", "ranker": {**sources["rec_model"]["requests"], "sha256": "0" * 64}}),
        ):
            with self.subTest(name=name):
                bad = deepcopy(sources)
                if current is None:
                    del bad["rec_model"]["current_bundle"]
                else:
                    bad["rec_model"]["current_bundle"].update(current)
                self.assert_no_release(common, bad, objects, name)

    def assert_no_release(self, common, sources, objects, name):
        output = self.output / name
        with patch.dict(os.environ, {"ML_RETRAINING_OUTPUT_ROOT": str(output)}), self.assertRaises(ValueError):
            prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)
        folder = output / common["run_id"] / "inputs"
        for file in ("check.json", "request.json"):
            self.assertFalse((folder / file).exists(), name)
        self.train.assert_not_called()

    def test_relation_policy_precedes_both_workers_even_without_held_out_queries(self):
        common, sources, objects = self.request(raw=True)
        sources["rec_model"].update(self.fit_files)
        for key, changes in (
            ("weights_missing", {}), ("short", {"cf_weights": [1, 2]}),
            ("boolean", {"cf_weights": [True, 0, 0]}), ("zero", {"cf_weights": [0, 0, 0]}),
            ("mode", {"cf_history_mode": "bad"}),
            ("days", {"cf_history_mode": "rolling", "cf_lookback_days": 0}),
            ("future", {"cf_history_start": common["cutoff_utc"]}),
        ):
            with self.subTest(case=key):
                bad = deepcopy(sources)
                policy = bad["rec_model"]["publication"]["policy"]
                if not changes:
                    del policy["cf_weights"]
                policy.update(changes)
                self.assert_no_release(common, bad, objects, key)

    def test_matching_hash_does_not_replace_comparison_input_checks(self):
        common, sources, objects = self.request(raw=True)
        broken = self.root / "corrupt-ranker.txt"
        broken.write_bytes(b"\xff\n")
        bad = deepcopy(sources)
        bad["rec_model"]["current_bundle"].update(mode="hybrid", ranker=ref(broken))
        self.assert_no_release(common, bad, objects, "hybrid")
        for name, tag, key, payload in (
            ("model", "current", "model", {}), ("missing_rates", "cart", "rates", {}),
            ("tree", "lightgbm", "preprocessor", {}),
            ("arity", "cart", "rates", {"cart_rates_without_with": [.1]}),
            ("boolean", "cart", "rates", {"cart_rates_without_with": [.1, True]}),
            ("range", "cart", "rates", {"cart_rates_without_with": [0, 1.1]}),
        ):
            with self.subTest(case=name):
                bad = deepcopy(sources)
                artifact = self.root / (name + ".json")
                write_json(artifact, payload)
                purchase = bad["conversion_model"]
                purchase["baseline_models"][tag][key] = str(artifact)
                purchase["baseline_sha256"][tag][key] = digest(artifact)
                self.assert_no_release(common, bad, objects, name)

    def test_wrong_purchase_tree_column_order_blocks_release_without_scoring(self):
        common, sources, objects = self.request(raw=True)
        self.tree.feature_name.return_value.reverse()
        self.assert_no_release(common, sources, objects, "order")
        self.tree.predict.assert_not_called()

    def test_code_version_is_bound_even_without_an_image_override(self):
        with patch.dict(os.environ):
            os.environ.pop("ML_TRAINING_GIT_COMMIT", None)
            common = self.request()
            checks = read_json(Path(common["input_check"]["path"]))["checks"]
            for model in MODELS:
                with self.subTest(model=model):
                    self.assertEqual(checks[model]["code_version"], common["models"][model]["code_version"])
                    broken = deepcopy(common)
                    broken["models"][model]["code_version"] = "b" * 40
                    with self.assertRaisesRegex(ValueError, "code_version"):
                        load_quality_audit(Mock(), "unused", broken)
                    with self.assertRaisesRegex(ValueError, "code_version"):
                        model_run_inputs(self.projected(model, broken), self.audit, self.targets)
            self.train.assert_not_called()

    def test_null_request_commit_uses_the_same_worker_image_on_retry(self):
        self.source["code_version"] = None
        with patch.dict(os.environ, ML_TRAINING_GIT_COMMIT="a" * 40):
            common = self.request()
            checks = read_json(Path(common["input_check"]["path"]))["checks"]
            for model in MODELS:
                self.assertEqual(checks[model]["code_version"], "a" * 40)
                context = model_run_inputs(self.projected(model, common), self.audit, self.targets)
                self.worker.training_input(context)
        with patch.dict(os.environ, ML_TRAINING_GIT_COMMIT="b" * 40):
            for model in MODELS:
                with self.assertRaisesRegex(ValueError, "code_version"):
                    model_run_inputs(self.projected(model, common), self.audit, self.targets)
        self.train.assert_not_called()

    def test_held_out_request_reaches_input_check_without_scoring(self):
        common, sources, objects = self.request(raw=True)
        self.add_evaluation(sources)
        result = prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)
        self.assertEqual(read_json(Path(result["input_check"]["path"]))["checks"]["rec_model"]["status"], "pass")
        context = model_run_inputs(self.projected("rec_model", result), self.audit, self.targets)
        self.assertEqual(self.worker.training_input(context)["replay_run_id"], common["replay_run_id"])
        self.train.assert_not_called()

    def test_evaluation_evidence_checked_before_releasing_the_pair(self):
        for name, changes in (
            ("truth_at_end", {"truth_final_at_utc": "2019-10-27T06:00:00Z"}),
            ("wrong_session", {"session_id": "another"}),
            ("wrong_prefix", {"visible_event_count": 1}), ("missing_readiness", {}),
            ("current_at_read", {}), ("candidate_at_read", {}), ("candidate_before_cutoff", {}),
        ):
            with self.subTest(name=name):
                common, sources, objects = self.request(raw=True)
                self.add_evaluation(sources, **changes)
                rec = sources["rec_model"]
                if name == "missing_readiness":
                    del rec["candidate_relation_ready_at_utc"]
                if name == "current_at_read":
                    rec["current_bundle"]["ready_at_utc"] = "2019-10-27T00:10:00Z"
                if name == "candidate_at_read":
                    rec["candidate_relation_ready_at_utc"] = "2019-10-27T00:10:00Z"
                if name == "candidate_before_cutoff":
                    rec["candidate_relation_ready_at_utc"] = "2019-10-26T00:10:00Z"
                self.assert_no_release(common, sources, objects, name)

    def test_no_ready_request_if_either_source_is_wrong(self):
        for day, model in zip((27, 28), MODELS):
            request, supplied, objects = self.request(day, raw=True)
            if model == "conversion_model":
                supplied[model]["worker_inputs"]["team_labels"]["sha256"] = "0" * 64
            else:
                supplied[model]["events"]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                prepare_cutoff_request(request, supplied, objects, "fixture", targets=self.targets)
            folder = self.output / request["run_id"] / "inputs"
            for file in ("check.json", "request.json"):
                self.assertFalse((folder / file).exists())
        self.train.assert_not_called()

    def test_retries_preserve_sealed_request_and_recheck_audit_and_policy(self):
        request, supplied, objects = self.request(raw=True)
        built = prepare_cutoff_request(request, supplied, objects, "fixture", targets=self.targets)
        folder = self.output / request["run_id"] / "inputs"
        hashes = {p: digest(p) for p in folder.glob("*.json")}
        with self.assertRaises(ValueError):
            prepare_cutoff_request(built, supplied, objects, "fixture", targets=self.targets)
        supplied["rec_model"]["publication"]["deploy_version"] = "rec-2026.12.12-2"
        with self.assertRaises(ValueError):
            prepare_cutoff_request(request, supplied, objects, "fixture", targets=self.targets)
        self.assertEqual(hashes, {p: digest(p) for p in folder.glob("*.json")})
        changed = {**self.audit, "passed_checks": 99, "evaluated_checks": 99}
        objects.objects[next(iter(objects.objects))] = json.dumps(changed).encode()
        with self.assertRaisesRegex(ValueError, "different audit"):
            load_quality_audit(objects, "fixture", built)
        for model in MODELS:
            with self.assertRaisesRegex(ValueError, "different targets"):
                model_run_inputs(self.projected(model, built), self.audit, {**self.targets, "changed": True})
        self.train.assert_not_called()

    def test_real_preparations_use_new_paths_in_one_process(self):
        for day in (27, 28):
            common = self.request(day)
            for model in MODELS:
                context = model_run_inputs(self.projected(model, common), self.audit, self.targets)
                selection = self.worker.training_input(context)
                key = "spec_sha256" if model == "conversion_model" else "input_manifest_sha256"
                self.assertEqual(selection[key], common["input_manifests"][model]["sha256"])
                actual = read_json(self.output / common["run_id"] / model / "request.json")
                self.assertEqual(actual["input_manifests"], common["input_manifests"])
        self.train.assert_not_called()

    def test_actual_shared_audit_reader_binds_the_attempt_to_both_inputs(self):
        from ml.retraining.tests.test_cutoff_claims import ConditionalObjects
        common = self.request()
        objects = ConditionalObjects()
        key = ("fixture", f"quality/{common['run_id']}/{common['snapshot_id']}/1.json")
        objects.objects[key] = json.dumps(self.audit).encode()
        self.assertEqual(load_quality_audit(objects, "fixture", common), self.audit)
        self.assertEqual(read_json(Path(common["input_check"]["path"]))["audit_attempt"], 1)
        for attempt in (None, 0, True, 1.0, "1", 2):
            with self.subTest(attempt=attempt):
                self.assert_refused({**common, "audit_attempt": attempt})
                changed = {**self.audit, "attempt": attempt}
                objects.objects[key] = json.dumps(changed).encode()
                with self.assertRaises(ValueError):
                    load_quality_audit(objects, "fixture", common)
                for model in MODELS:
                    with self.assertRaises(ValueError):
                        model_run_inputs(self.projected(model, common), changed, self.targets)
        self.train.assert_not_called()

    def test_one_failed_preparation_keeps_the_other_claim_retryable(self):
        from ml.retraining.tests.test_cutoff_claims import ConditionalObjects
        from ml.retraining.airflow_tasks import claim_training_cutoff
        objects = ConditionalObjects()
        self.enterContext(patch.dict(os.environ, MODEL_BUCKET="fixture", MODEL_PREFIX="models"))
        self.enterContext(patch("boto3.client", return_value=objects))
        for day, (first, second) in enumerate((MODELS, MODELS[::-1]), 27):
            common = self.request(day)
            contexts = {m: model_run_inputs(self.projected(m, common), self.audit, self.targets) for m in MODELS}
            selected = self.worker.training_input(contexts[first])
            claim_training_cutoff(contexts[first], selected)
            snapshot = dict(objects.objects)
            broken = deepcopy(contexts[second])
            broken["input_manifests"][second]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                self.worker.training_input(broken)
            again = self.worker.training_input(contexts[first])
            claim_training_cutoff(contexts[first], again)
            with self.assertRaisesRegex(ValueError, "Existing S3 object differs"):
                claim_training_cutoff({**contexts[first], "run_id": "other"}, selected)
            self.assertEqual(objects.objects, snapshot)
            claim_training_cutoff(contexts[second], self.worker.training_input(contexts[second]))
            self.assertGreater(len(objects.objects), len(snapshot))
        self.train.assert_not_called()

    def test_either_missing_or_changed_manifest_blocks_both(self):
        common = self.request()
        for bad in MODELS:
            for error in ("missing", "hash", "path", "source", "cutoff", "sample", "status"):
                with self.subTest(bad=bad, error=error):
                    broken = deepcopy(common)
                    refs = broken["input_manifests"]
                    if error == "missing":
                        del refs[bad]
                    elif error == "hash":
                        refs[bad]["sha256"] = "a" * 64
                    elif error == "path":
                        refs[bad]["path"] = "relative.json"
                    elif error == "status":
                        receipt = read_json(Path(common["input_check"]["path"]))
                        receipt["checks"][bad]["status"] = "failed"
                        path = self.root / "failed.json"
                        write_json(path, receipt)
                        broken["input_check"] = ref(path)
                    else:
                        spec = read_json(Path(refs[bad]["path"]))
                        binding = spec["request" if bad == "conversion_model" else "binding"]
                        binding[{"source": "delta_versions", "cutoff": "cutoff_utc",
                                 "sample": "sample_version"}[error]] = "other"
                        path = self.root / "changed.json"
                        write_json(path, spec)
                        refs[bad] = ref(path)
                    self.assert_refused(broken)

    def assert_refused(self, common):
        with self.assertRaises(ValueError):
            load_quality_audit(Mock(), "unused", common)
        for model in MODELS:
            with self.assertRaises(ValueError):
                model_run_inputs(self.projected(model, common), self.audit, self.targets)
        self.assertFalse(self.output.exists())

    def assert_rollback(self, worker, context):
        # Exercise the team's rollback call and API confirmation without touching live services.
        import importlib
        import sys
        with patch.dict(sys.modules, {"airflow.sdk": Mock()}):
            dag = importlib.import_module("mlops.retraining_dag")
        previous = context["current_version"]
        field = context["model"] + "_version"
        publisher = Mock(version_field=field)
        publisher.current.return_value = {field: previous, "mlflow_version": "1", "bundle_sha256": "a" * 64}
        publisher.registry.get_model_version_by_alias.return_value = Mock(
            version="1", tags={"deploy_version": previous, "bundle_sha256": "a" * 64})
        with patch("mlops.model_versions.configured_publisher", return_value=publisher), \
                patch.object(dag, "_read_serving_version", return_value=publisher.current.return_value) as api:
            dag.PublishingWorker(worker).rollback(context, "trial", previous)
            publisher.change.assert_called_once_with("rollback", context["run_id"], "trial",
                target_version=previous, live_feature=worker.live_feature_version(context))
            api.assert_called_once()

    def test_service_factories_read_each_cutoff_without_fixed_manifests(self):
        settings = {
            "ML_CONVERSION_VALIDATION_FACTORY": "ml.retraining.service_validation:create_conversion_validation",
            "ML_RECOMMENDATION_INPUT_FACTORY": "ml.retraining.service_validation:create_recommendation_inputs",
            "ML_RETRAINING_OUTPUT_ROOT": str(self.root),
            "ML_RECOMMENDATION_INPUT_MANIFEST": "",
            "MODEL_VERSION_API": "https://team.invalid",
            "MODEL_VERSION_TOKEN_FILE": "/run/secrets/test",
        }
        with patch.dict(os.environ, settings):
            os.environ.pop("ML_CONVERSION_RUN_SPEC", None)
            worker = create_worker()
            for day in (27, 28):
                common, sources, objects = self.request(day, raw=True)
                for model in MODELS:
                    path = self.root / f"probe-{model}-{day}.json"
                    write_json(path, {"run_id": common["run_id"], "model": model,
                                      "source": "deployed-input-probe", "status": "pass",
                                      "current_version": common["models"][model]["current_version"],
                                      "live_feature_version": f"synthetic-{model}-{day}",
                                      "checked_at_utc": common["cutoff_utc"]})
                    sources[model]["service_validation"] = {
                        "model_info_url": f"https://team.invalid/internal/model-version/{model}",
                        "token_file": settings["MODEL_VERSION_TOKEN_FILE"],
                        "online_evidence": ref(path), "probe_inputs": ref(path),
                    }
                built = prepare_cutoff_request(common, sources, objects, "fixture", targets=self.targets)
                audit = load_quality_audit(objects, "fixture", built)
                for model in MODELS:
                    context = model_run_inputs(self.projected(model, built), audit, self.targets)
                    selected = worker.training_input(context)
                    field = "spec_sha256" if model == "conversion_model" else "input_manifest_sha256"
                    self.assertEqual(selected[field], built["input_manifests"][model]["sha256"])
                    other = next(m for m in MODELS if m != model)
                    path = Path(built["input_manifests"][other]["path"])
                    backup = path.with_suffix(".unavailable")
                    path.rename(backup)
                    try:
                        self.assertEqual(worker.live_feature_version(context), f"synthetic-{model}-{day}")
                        self.assert_rollback(worker, context)
                        with self.assertRaises((OSError, ValueError)):
                            worker.training_input(context)
                        broken = deepcopy(context)
                        broken["input_manifests"][model]["sha256"] = "0" * 64
                        with self.assertRaises(ValueError):
                            worker.live_feature_version(broken)
                    finally:
                        backup.rename(path)
        self.train.assert_not_called()

    def test_missing_fixed_paths_do_not_expand_the_output_boundary(self):
        from ml.retraining.cutoff_inputs import scoped_path
        with patch.dict(os.environ, {"ML_RECOMMENDATION_INPUT_MANIFEST": ""}):
            self.assertEqual(scoped_path(self.output), self.output)
            with self.assertRaisesRegex(ValueError, "shared ML mount"):
                scoped_path(self.root / "outside.json")

    def test_no_fallback_on_incomplete_requests(self):
        common = self.request()
        for keys in (("input_mode",), ("input_check",), ("input_check", "input_manifests")):
            self.assert_refused({k: v for k, v in common.items() if k not in keys})

    def test_outside_paths_and_saved_resume_are_refused(self):
        common = self.request()
        for path in (self.root.parent / "outside.json", self.root / ".." / "other.json"):
            broken = deepcopy(common)
            broken["input_check"]["path"] = str(path)
            self.assert_refused(broken)
        with patch.dict(os.environ, {"ML_RECOMMENDATION_REGISTRATION_RESUME_SPEC": "saved"}):
            self.assert_refused(common)

    def test_nested_reference_cannot_escape_and_authentication_cannot_be_overridden(self):
        original = self.rec["events"]["path"]
        self.rec["events"]["path"] = str(self.root.parent / "other.jsonl")
        with self.assertRaisesRegex(ValueError, "shared ML mount"):
            self.request()
        self.rec["events"]["path"] = original
        self.rec["service_validation"] = {"model_info_url": "https://other.invalid"}
        with patch.dict(os.environ, {"MODEL_VERSION_API": "https://team.invalid"}), \
                self.assertRaisesRegex(ValueError, "authentication"):
            self.request()

    def test_failed_second_preparation_cannot_emit_a_receipt(self):
        self.rec["selection"]["sample_user_list_sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            self.request()
        self.assertFalse((self.root / "check-27.json").exists())
