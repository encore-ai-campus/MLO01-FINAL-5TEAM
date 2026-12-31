"""ML worker wiring with real tiny ranking and mocked external DB/registration."""

from datetime import datetime, timezone
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.retraining.recommendation_worker import RecommendationWorker, create_worker, pin
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_recommendation_stages import FixtureQueries
from ml.retraining.tests.test_steps import request, selection


class WorkerInputs(FixtureQueries):
    def __init__(self):
        super().__init__("dev")
        self.metadata = {"deploy_version": "rec-2026.12.01-1", "feature_version": "synthetic-feature", "policy": self.cfg}
        self.live = "synthetic-feature"
        self.preflight = True

    def training_input(self, context):
        return {**selection(context), "sample_user_list_sha256": self.sample_sha(), "relation_data_version": "a" * 64}

    def publication(self, context):
        return self.metadata

    def build_relations(self, context, selected, output):
        output.mkdir(exist_ok=True)
        neighbors = {"10": [[20, .9], [30, .6]]}
        csv = b'retriever_version,source_item_id,neighbor_item_id,similarity,neighbor_rank\nrel-new,10,20,0.9,1\nrel-new,10,30,0.6,2\n'
        (output / "neighbors.json").write_text(json.dumps(neighbors), encoding="utf-8")
        (output / "item_neighbors.csv").write_bytes(csv)
        common = dict(bundle_version="bundle-rel-new", retriever_version="rel-new", relation_rows=2, event_db_sha256="e" * 64)
        checksums = {name: sha256((output / name).read_bytes()).hexdigest() for name in ("item_neighbors.csv", "neighbors.json")}
        manifest = {**common, "data_version": "a" * 64, "checksums": checksums,
                    "retriever_snapshots": [{"version": "rel-new", "cutoff_ts": self.cutoff}]}
        generation = {**common, "cutoff": context["cutoff_utc"], "manifest_sha256": "a" * 64,
                      "relation_csv_sha256": checksums["item_neighbors.csv"],
                      "support": {"newest_event_ts": self.split + 53,
                                  "cutoff_ts": self.cutoff, "relations": 2}}
        for name, value in (("manifest.json", manifest), ("export_report.json", generation)):
            (output / name).write_text(json.dumps(value), encoding="utf-8")
        return output

    def live_feature_version(self, context):
        return self.live

    def serving_validation_passed(self, context, candidate, registration):
        return self.preflight

    def published_recommendation_passed(self, context, candidate):
        raise AssertionError("A preflight must not issue live requests")


class RecommendationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = WorkerInputs()
        self.worker = RecommendationWorker(self.source, self.root, repeats=20)
        self.context = {**request("rec_model"), "targets": load_targets()}
        self.enterContext(patch.dict(os.environ, {"REC_POSTGRES_DSN": "not-a-real-connection"}))
        self.connect = self.enterContext(patch("psycopg.connect"))
        self.importer = self.enterContext(patch("ml.rec_model.load_postgres_relations.load_relations", side_effect=self.ready))

    def ready(self, connection, export):
        manifest = json.loads((export / "manifest.json").read_bytes())
        return {"state": "ready", "retriever_version": "rel-new", "relation_rows": 2,
                "relation_csv_sha256": manifest["checksums"]["item_neighbors.csv"],
                "source_json_sha256": manifest["checksums"]["neighbors.json"], "json_batch_matches": True,
                "data_cutoff_at": self.context["cutoff_utc"],
                "train_cutoff_at": datetime.fromtimestamp(self.source.split + 53, timezone.utc).isoformat()}

    def trained(self):
        selected = self.worker.training_input(self.context)
        relation = self.worker.build_relations(self.context, selected)
        return self.worker.train(self.context, selected, relation)

    def test_real_train_reload_compare_and_retry_keep_one_deployment_identity(self):
        candidate = self.trained()
        self.assertEqual(candidate, "rec-2026.12.01-1")
        root = self.worker.directory(self.context)
        before = (root / "candidate/ranker.txt").read_bytes()
        self.assertEqual(self.trained(), candidate)
        self.assertEqual((root / "candidate/ranker.txt").read_bytes(), before)
        report = self.worker.compare(self.context, candidate)
        self.assertEqual(report["candidate_version"], candidate)
        self.assertEqual(report["bundle"]["ndcg"]["requests_with_truth"], 4)
        training = json.loads((root / "candidate/training.json").read_bytes())
        self.assertEqual(training["price_policy"], "zero-as-missing-v1")
        self.assertEqual(len(training["features"]), 18)
        self.assertEqual(training["sample_user_list_sha256"], self.source.sample_sha())
        self.assertEqual(training["code_version"], self.context["code_version"])
        self.assertGreater(training["probe_distinct_scores"], 1)
        self.assertEqual(self.worker.compare(self.context, candidate), report)
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.worker.registration_inputs(self.context, candidate)

    def test_run_selection_and_published_policy_are_immutable(self):
        selected = self.worker.training_input(self.context)
        for change in ({"snapshot_id": "another"}, {"current_version": "another"}, {"code_version": "b" * 40}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Frozen"):
                self.worker.training_input({**self.context, **change})
        self.source.metadata = {**self.source.metadata, "deploy_version": "rec-2026.12.01-2"}
        with self.assertRaisesRegex(ValueError, "Frozen"):
            self.worker.training_input(self.context)
        with self.assertRaisesRegex(ValueError, "Frozen"):
            self.worker.build_relations(self.context, {**selected, "sample_user_list_sha256": "f" * 64})
        self.connect.assert_not_called()

    def test_non_top_ten_publication_policy_stops_in_preparation(self):
        for limit in (5, 11, "10", 10.0, None):
            with self.subTest(limit=limit):
                policy = dict(self.source.cfg)
                if limit is None:
                    policy.pop("recommendation_limit")
                else:
                    policy["recommendation_limit"] = limit
                self.source.metadata = {**self.source.metadata, "policy": policy}
                with self.assertRaisesRegex(ValueError, "recommendation_limit"):
                    self.worker.training_input(self.context)
        root = self.worker.directory(self.context)
        self.assertFalse((root / "publication.json").exists())
        self.assertFalse((root / "selection.json").exists())
        self.connect.assert_not_called()

    def test_resumed_run_rechecks_the_frozen_publication_policy(self):
        root = self.worker.directory(self.context)
        selected = self.source.training_input(self.context)
        pin(root / "publication.json", {**self.source.metadata,
                                       "policy": {**self.source.cfg, "recommendation_limit": 5}})
        with patch.object(self.source, "build_relations", wraps=self.source.build_relations) as build:
            with self.assertRaisesRegex(ValueError, "recommendation_limit"):
                self.worker.build_relations(self.context, selected)
            build.assert_not_called()
        with self.assertRaisesRegex(ValueError, "recommendation_limit"):
            self.worker.stage(self.context)
        self.connect.assert_not_called()

    def test_bad_relation_cutoff_or_input_stops_before_db(self):
        selected = self.worker.training_input(self.context)
        with patch.object(self.source, "build_relations", wraps=self.source.build_relations) as builder:
            for key, value in (("cutoff_utc", "2019-11-14T00:00:00Z"), ("relation_data_version", "b" * 64)):
                # Fresh run output so the test reaches export identity validation.
                context = {**self.context, "run_id": "bad-" + key}
                if key == "cutoff_utc":
                    context[key] = value
                pin(self.worker.directory(context) / "publication.json", self.source.metadata)
                bad = {**selected, key: value} if key == "relation_data_version" else selected
                with self.subTest(key=key), self.assertRaises(ValueError):
                    self.worker.build_relations(context, bad)
            self.assertEqual(builder.call_count, 2)
        self.connect.assert_not_called()

    def test_relation_failure_does_not_start_training(self):
        selected = self.worker.training_input(self.context)
        self.importer.side_effect = ValueError("not ready")
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.worker.build_relations(self.context, selected)
        self.assertFalse((self.worker.directory(self.context) / "candidate").exists())

    def test_candidate_bundle_reuses_existing_registry_format_without_publishing(self):
        candidate = self.trained()
        # Only exercise packaging here; four synthetic evaluation requests do not
        # satisfy the real promotion policy, which is covered by the preceding test.
        with patch("ml.retraining.recommendation_worker.recommendation_decision", return_value="candidate"):
            bundle, receipt, relation = self.worker.registration_inputs(self.context, candidate)
            self.assertEqual(self.worker.registration_inputs(self.context, candidate), (bundle, receipt, relation))
        from ml.retraining.ranking_selection import validate_selection_artifacts
        files = {name: (bundle / name).read_bytes() for name in
                 ("ranker.txt", "policy.json", "serving-selection.json", "ranking-comparison.json")}
        self.assertEqual(validate_selection_artifacts(files, relation["retriever_version"])["rec_model_version"], candidate)
        self.assertEqual(receipt["model_sha256"], sha256((bundle / "ranker.txt").read_bytes()).hexdigest())
        self.assertEqual(receipt["input_tables"], self.context["delta_versions"])
        self.assertEqual(receipt["train_cutoff_at"], "2019-11-14T00:00:53+00:00")
        self.assertEqual(json.loads((bundle / "price-model.json").read_bytes())["price_policy"], "zero-as-missing-v1")
        (bundle / "policy.json").write_text("{}", encoding="utf-8")
        with patch("ml.retraining.recommendation_worker.recommendation_decision", return_value="candidate"), \
                self.assertRaisesRegex(ValueError, "checksum"):
            self.worker.registration_inputs(self.context, candidate)

    def test_serving_gate_requires_registration_and_matching_live_feature(self):
        candidate = self.trained()
        root = self.worker.directory(self.context)
        publisher = Mock()
        publisher.current.return_value = {"rec_model_version": self.context["current_version"],
                                         "settings": {"feature_schema_version": self.source.live}}
        self.enterContext(patch("mlops.model_versions.configured_publisher", return_value=publisher))
        with self.assertRaises(FileNotFoundError):
            self.worker.serving_validation_passed(self.context, candidate)
        (root / "registration-result.json").write_text(json.dumps({"rec_model_version": candidate}), encoding="utf-8")
        self.assertTrue(self.worker.serving_validation_passed(self.context, candidate))
        self.source.live = "different-online-definition"
        self.assertFalse(self.worker.serving_validation_passed(self.context, candidate))
        self.source.live = None
        self.assertFalse(self.worker.serving_validation_passed(self.context, candidate))
        self.source.live = self.source.metadata["feature_version"]
        self.source.preflight = 1
        self.assertFalse(self.worker.serving_validation_passed(self.context, candidate))
        (root / "registration-result.json").write_text(json.dumps({"rec_model_version": "another"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "different registered"):
            self.worker.serving_validation_passed(self.context, candidate)

    def test_input_policy_mismatch_stops_before_ranker_fit(self):
        selected = self.worker.training_input(self.context)
        relation = self.worker.build_relations(self.context, selected)
        from ml.retraining.recommendation_stages import fit_stream
        split, rows = fit_stream(self.source, self.context, selected)
        rows = list(rows)
        rows[0][2]["team_input"]["config"] = {**self.source.cfg, "purchase_exclusion_days": 1}
        with patch.object(self.source, "stream_fit_queries", return_value=(split, rows), create=True), \
                self.assertRaisesRegex(ValueError, "policy"):
            self.worker.train(self.context, selected, relation)
        self.assertFalse((self.worker.directory(self.context) / "candidate").exists())

    def test_registration_calls_existing_function_without_production_change(self):
        candidate = self.trained()
        result = {"rec_model_version": candidate, "production_before": "2", "production_after": "2"}
        # This boundary test mocks all MLflow calls; it needs no installed service client.
        with patch.dict("sys.modules", {"mlflow": Mock()}), \
                patch.dict(os.environ, {"MLFLOW_TRACKING_URI": "http://unused.invalid", "MODEL_BUCKET": "synthetic",
                                     "MLFLOW_EXPERIMENT_ID": "1"}), \
                patch("ml.retraining.recommendation_worker.recommendation_decision", return_value="candidate"), \
                patch("mlflow.set_tracking_uri"), patch("mlflow.set_registry_uri"), patch("mlflow.MlflowClient"), \
                patch("boto3.client"), patch("ml.trial_registry.register_trial", return_value=result) as register:
            self.worker.register_candidate(self.context, candidate)
            self.assertEqual(register.call_args.args[2], self.context["run_id"])
            self.assertEqual(register.call_args.args[5], "rec_model")
            self.assertEqual(register.call_args.args[7]["deploy_version"], candidate)
            self.assertTrue(register.call_args.kwargs["shared"])
            self.assertEqual(register.call_args.kwargs["relation"]["retriever_version"], "rel-new")
        self.assertEqual(json.loads((self.worker.directory(self.context) / "registration-result.json").read_bytes()), result)

    def test_relation_last_action_tampering_is_not_hidden(self):
        candidate = self.trained()
        path = self.worker.directory(self.context) / "relation.json"
        relation = json.loads(path.read_bytes())
        relation["train_cutoff_at"] = "2019-11-14T23:59:59Z"
        path.write_text(json.dumps(relation), encoding="utf-8")
        with patch("ml.retraining.recommendation_worker.recommendation_decision", return_value="candidate"), \
                self.assertRaisesRegex(ValueError, "Relation registration evidence differs"):
            self.worker.registration_inputs(self.context, candidate)

    def test_factory_does_no_io_or_dependency_construction_during_dag_parse(self):
        with patch.dict(os.environ, {"ML_RECOMMENDATION_INPUT_FACTORY": "ml.team_adapter:create_inputs",
                                     "ML_RETRAINING_OUTPUT_ROOT": str(self.root)}), \
                patch("ml.retraining.recommendation_worker.factory", return_value=self.source) as builder:
            worker = create_worker()
            builder.assert_not_called()
            self.assertEqual(list(self.root.iterdir()), [])
            worker.training_input(self.context)
            builder.assert_called_once_with("ml.team_adapter:create_inputs")
            with self.assertRaisesRegex(ValueError, "203"):
                worker.training_input({**self.context, "model": "conversion_model"})
        self.connect.assert_not_called()

    def test_confirmed_zero_thresholds_still_defer_an_underfilled_worker_run(self):
        # Four fixture requests remain below the provisional 100-request gate.
        # Confirmed gain/drop values must not turn missing population evidence into registration.
        self.assertEqual(self.context["targets"]["T-RET-08"]["minimum_ndcg_gain"], 0)
        self.assertEqual(self.context["targets"]["T-RET-08"]["maximum_auxiliary_drop"], 0)
        from ml.retraining.airflow_tasks import add_model_tasks
        from ml.retraining.tests.test_steps import quality
        sdk = SimpleNamespace(task=lambda fn=None, **kw: fn if fn else (lambda f: f),
                              task_group=lambda **kw: lambda f: f,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        release = Mock()
        with patch.dict(sys.modules, {"airflow.sdk": sdk}), \
                patch("ml.retraining.airflow_tasks.claim_training_cutoff"), \
                patch.object(self.worker, "register_candidate", wraps=self.worker.register_candidate) as register:
            result = add_model_tasks("rec_model", self.context, quality(), self.context["targets"],
                                     self.worker, release_candidate=release)
        self.assertEqual(result, "defer")
        release.assert_called_once_with(self.context, self.source.metadata["deploy_version"])
        register.assert_not_called()
        self.assertTrue((self.worker.directory(self.context) / "evaluation/report.json").is_file())


class RecommendationServingContractTests(unittest.TestCase):
    """Exercise publication preflight without fitting or contacting services."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.context = request("rec_model")
        self.candidate = "rec-2026.12.02-1"
        self.source = SimpleNamespace(live_feature_version=Mock(return_value="feature-v2"),
                                      published_recommendation_passed=Mock(return_value=True),
                                      serving_validation_passed=Mock(return_value=True))
        self.worker = RecommendationWorker(self.source, self.root)
        root = self.worker.directory(self.context)
        pin(root / "candidate-id.json", {"deploy_version": self.candidate,
                                          "training_candidate_id": "synthetic-only"})
        pin(root / "publication.json", {"feature_version": "feature-v2"})
        pin(root / "registration-result.json", {"rec_model_version": self.candidate})
        pin(root / "relation.json", {"retriever_version": "synthetic-relation"})
        self.publisher = Mock()
        self.pointer = {"rec_model_version": self.context["current_version"],
                        "settings": {"feature_schema_version": "feature-v2"}}
        self.publisher.current.side_effect = lambda: self.pointer
        self.configured = self.enterContext(patch("mlops.model_versions.configured_publisher",
                                                 return_value=self.publisher))

    def test_file_only_adapter_defers_before_attempting_a_switch(self):
        del self.source.published_recommendation_passed
        self.assertFalse(self.worker.serving_validation_passed(self.context, self.candidate))
        self.source.serving_validation_passed.assert_not_called()

    def test_matching_actual_current_candidate_and_live_features_pass(self):
        self.assertTrue(self.worker.serving_validation_passed(self.context, self.candidate))
        self.configured.assert_called_once_with("rec_model")
        self.publisher.current.assert_called_once_with()
        self.source.serving_validation_passed.assert_called_once_with(self.context, self.candidate,
            {"rec_model_version": self.candidate, "retriever_version": "synthetic-relation"})
        self.publisher.change.assert_not_called()

    def test_current_v1_candidate_and_live_v2_defer(self):
        self.pointer["settings"]["feature_schema_version"] = "feature-v1"
        self.assertFalse(self.worker.serving_validation_passed(self.context, self.candidate))
        self.source.serving_validation_passed.assert_not_called()
        self.publisher.change.assert_not_called()

    def test_changed_actual_current_version_defers_even_when_features_match(self):
        self.pointer["rec_model_version"] = "rec-2026.12.01-9"
        self.assertFalse(self.worker.serving_validation_passed(self.context, self.candidate))
        self.source.serving_validation_passed.assert_not_called()

    def test_missing_current_version_or_feature_evidence_defers(self):
        for pointer in ({}, {"rec_model_version": self.context["current_version"]},
                        {"rec_model_version": self.context["current_version"], "settings": {}}):
            with self.subTest(pointer=pointer):
                self.pointer = pointer
                self.assertFalse(self.worker.serving_validation_passed(self.context, self.candidate))
        self.source.serving_validation_passed.assert_not_called()

    def test_malformed_current_evidence_is_an_error(self):
        for pointer in ([], {"rec_model_version": 1}, {"rec_model_version": " "},
                        {"rec_model_version": self.context["current_version"], "settings": []},
                        {"rec_model_version": self.context["current_version"],
                         "settings": {"feature_schema_version": " "}},
                        {"rec_model_version": self.context["current_version"],
                         "settings": {"feature_schema_version": 2}}):
            with self.subTest(pointer=pointer), self.assertRaises(ValueError):
                self.pointer = pointer
                self.worker.serving_validation_passed(self.context, self.candidate)
        self.source.serving_validation_passed.assert_not_called()

    def test_current_read_error_is_not_a_success_or_defer(self):
        self.publisher.current.side_effect = RuntimeError("current pointer unavailable")
        with self.assertRaisesRegex(RuntimeError, "current pointer unavailable"):
            self.worker.serving_validation_passed(self.context, self.candidate)
        self.source.serving_validation_passed.assert_not_called()

    def test_existing_infra_bypasses_preflight_for_own_committed_retries(self):
        sdk = SimpleNamespace(DAG=object, get_current_context=lambda: {}, task=lambda f: f)
        with patch.dict(sys.modules, {"airflow.sdk": sdk}):
            publisher_type = importlib.import_module("mlops.retraining_dag").PublishingWorker
        wrapped = publisher_type(self.worker)
        for action, version, expected, target in (
                ("promote", self.candidate, self.context["current_version"], self.candidate),
                ("rollback", self.context["current_version"], self.candidate, self.context["current_version"])):
            self.pointer = {"rec_model_version": version, "settings": {"feature_schema_version": "feature-v1"},
                            "publication": {"intent": {"action": action, "run_id": self.context["run_id"],
                                                       "expected": expected, "target_version": target}}}
            with self.subTest(action=action), patch.object(self.worker, "serving_validation_passed") as validation:
                self.assertTrue(wrapped.serving_validation_passed(self.context, self.candidate))
                validation.assert_not_called()
                if action == "rollback":
                    self.assertEqual(wrapped.switch(self.context, self.candidate), self.context["current_version"])
        self.publisher.change.assert_not_called()

    def test_another_runs_publication_does_not_bypass_current_feature_check(self):
        sdk = SimpleNamespace(DAG=object, get_current_context=lambda: {}, task=lambda f: f)
        with patch.dict(sys.modules, {"airflow.sdk": sdk}):
            publisher_type = importlib.import_module("mlops.retraining_dag").PublishingWorker
        self.pointer["settings"]["feature_schema_version"] = "feature-v1"
        self.pointer["publication"] = {"intent": {"action": "promote", "run_id": "another-run",
                                                "target_version": self.candidate}}
        self.assertFalse(publisher_type(self.worker).serving_validation_passed(self.context, self.candidate))
        self.source.serving_validation_passed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
