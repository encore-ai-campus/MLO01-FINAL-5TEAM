"""Check ML task calls against the infra publisher; external services are mocked."""

import importlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import purchase_report, quality, recommendation_report, request, selection


class PublishingContractTests(unittest.TestCase):
    def setUp(self):
        self.functions, self.options = {}, {}
        self.enterContext(patch("ml.retraining.airflow_tasks.claim_training_cutoff"))

        def task(fn=None, **options):
            def decorate(fn):
                self.functions[fn.__name__] = fn
                self.options[fn.__name__] = options
                return fn
            return decorate(fn) if fn is not None else decorate

        sdk = SimpleNamespace(task=task, task_group=lambda **kw: lambda fn: fn, DAG=object,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        self.enterContext(patch.dict(sys.modules, {"airflow.sdk": sdk}))
        self.publisher_type = importlib.import_module("mlops.retraining_dag").PublishingWorker

    def inputs(self, model, decision="candidate"):
        spec, policy = request(model), load_targets()
        spec["evaluation_period_utc"] = purchase_report()["period_utc"]
        worker = Mock()
        worker.training_input.side_effect = selection
        worker.build_relations.return_value = "synthetic-relation"
        worker.train.return_value = "synthetic-new"
        report = purchase_report() if model == "conversion_model" else recommendation_report()
        report.update(run_id=spec["run_id"], current_version=spec["current_version"],
                      candidate_version=worker.train.return_value)
        if model == "conversion_model":
            report["decision"]["model_versions"] = {"current": spec["current_version"], "candidate": "synthetic-new"}
            if decision == "defer":
                report["evaluation"]["all"]["purchase_visits"] = 99
            elif decision == "keep":
                report["evaluation"]["all"]["models"]["candidate"]["brier_score"] = .11
                report["decision"]["status"] = "keep_current_metrics"
        else:
            policy["T-RET-08"].update(minimum_ndcg_gain=.01, maximum_auxiliary_drop=.01)
            if decision == "defer":
                policy["T-RET-08"]["minimum_ndcg_gain"] = None
            elif decision == "keep":
                report["relation"]["recall"]["comparison"]["mean_delta"] = -.1
        worker.compare.return_value = report
        worker.serving_validation_passed.return_value = True
        worker.serving_version_is_healthy.return_value = True
        worker.published_recommendation_passed.return_value = True
        worker.switch.return_value = spec["current_version"]
        return spec, policy, worker

    def test_missing_recommendation_probe_defers_before_registration(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                spec, policy, training = self.inputs("rec_model")
                if missing:
                    del training.published_recommendation_passed
                else:
                    training.published_recommendation_passed = None
                worker = self.publisher_type(training)
                worker.serving_validation_passed = Mock(return_value=True)
                worker.switch = Mock(return_value=spec["current_version"])
                worker.serving_version_is_healthy = Mock(return_value=True)
                worker.rollback = Mock()
                release = Mock()
                with patch("builtins.print") as output:
                    result = add_model_tasks("rec_model", spec, quality(), policy, worker,
                                             release_candidate=release)
                self.assertEqual(result, "defer")
                training.register_candidate.assert_not_called()
                worker.serving_validation_passed.assert_not_called()
                worker.switch.assert_not_called()
                worker.rollback.assert_not_called()
                release.assert_called_once_with(training.train.call_args.args[0], "synthetic-new")
                self.assertTrue(any("missing_recommendation_probe" in str(c) for c in output.call_args_list))

    def test_configured_file_adapter_defers_before_packaging_or_registration(self):
        from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
        from ml.retraining.recommendation_worker import ConfiguredWorker, RecommendationWorker

        spec, policy, stages = self.inputs("rec_model")
        inputs = object.__new__(FrozenRecommendationInputs)
        with TemporaryDirectory() as directory, \
                patch("ml.retraining.recommendation_worker.factory", return_value=inputs), \
                patch.object(RecommendationWorker, "registration_inputs", return_value=({}, {}, {})) as package, \
                patch.object(RecommendationWorker, "directory", return_value=Path(directory)), \
                patch.dict(os.environ, {"MLFLOW_TRACKING_URI": "http://unused.invalid", "MODEL_BUCKET": "test",
                                        "MLFLOW_EXPERIMENT_ID": "1"}), \
                patch.dict(sys.modules, {"mlflow": Mock()}), patch("boto3.client"), \
                patch("ml.trial_registry.register_trial", return_value={"rec_model_version": "synthetic-new",
                      "production_before": "1", "production_after": "1"}) as register, patch("builtins.print") as output:
            configured = ConfiguredWorker("ml.retraining.recommendation_inputs:create_inputs", directory)
            for name in ("training_input", "build_relations", "train", "compare"):
                setattr(configured, name, getattr(stages, name))
            worker = self.publisher_type(configured)
            worker.serving_validation_passed = Mock(return_value=False)
            release = Mock()
            decision = add_model_tasks("rec_model", spec, quality(), policy, worker, release_candidate=release)
            self.assertEqual(decision, "defer")
            package.assert_not_called()
            register.assert_not_called()
            worker.serving_validation_passed.assert_not_called()
            release.assert_called_once_with(stages.train.call_args.args[0], "synthetic-new")
            self.assertTrue(any("missing_recommendation_probe" in str(c) for c in output.call_args_list))

    def test_purchase_does_not_require_a_recommendation_probe(self):
        spec, policy, worker = self.inputs("conversion_model")
        del worker.published_recommendation_passed
        self.assertEqual(add_model_tasks("conversion_model", spec, quality(), policy, worker), "switched")
        worker.register_candidate.assert_called_once()
        worker.switch.assert_called_once()
        worker.rollback.assert_not_called()

    def test_retry_after_committed_switch_without_probe_restores_previous_version(self):
        spec, policy, training = self.inputs("rec_model")
        worker = self.publisher_type(training)
        worker.serving_version_is_healthy = Mock(return_value=True)
        candidate = training.train.return_value
        intent = {"action": "promote", "run_id": spec["run_id"], "expected": spec["current_version"],
                  "target_version": candidate}
        publisher = Mock()
        publisher.current.side_effect = [{}, {}, {"publication": {"intent": intent}}, {"publication": {"intent": intent}}]
        publisher.change.side_effect = [ConnectionError("lost response"), None, None]
        release = Mock()
        with patch("mlops.model_versions.configured_publisher", return_value=publisher):
            with self.assertRaisesRegex(ConnectionError, "lost response"):
                add_model_tasks("rec_model", spec, quality(), policy, worker, release_candidate=release)
            del training.published_recommendation_passed
            context = training.train.call_args.args[0]
            decision = self.functions["apply"](context, {"decision": "candidate", "candidate": candidate})
        self.assertEqual(decision, "rolled_back")
        self.assertEqual([call.args[0] for call in publisher.change.call_args_list], ["promote", "promote", "rollback"])
        self.assertEqual(publisher.change.call_args_list[0], publisher.change.call_args_list[1])
        self.assertEqual(publisher.change.call_args.kwargs["target_version"], spec["current_version"])
        worker.serving_version_is_healthy.assert_called_with(
            {**context, "current_version": candidate}, spec["current_version"])
        training.train.assert_called_once()
        training.register_candidate.assert_called_once()
        release.assert_not_called()

    def test_only_recommendation_requires_post_switch_response(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, worker = self.inputs(model)
                worker.published_recommendation_passed.return_value = False
                result = add_model_tasks(model, spec, quality(), policy, worker)
                if model == "rec_model":
                    self.assertEqual(result, "rolled_back")
                    worker.published_recommendation_passed.assert_called_once()
                    worker.rollback.assert_called_once()
                else:
                    self.assertEqual(result, "switched")
                    worker.published_recommendation_passed.assert_not_called()
                    worker.rollback.assert_not_called()

    def test_probe_failure_restores_previous_model_before_propagation(self):
        spec, policy, worker = self.inputs("rec_model")
        worker.published_recommendation_passed.side_effect = TimeoutError("probe")
        with self.assertRaisesRegex(TimeoutError, "probe"):
            add_model_tasks("rec_model", spec, quality(), policy, worker)
        worker.rollback.assert_called_once_with(worker.train.call_args.args[0], "synthetic-new", spec["current_version"])

    def test_keep_and_defer_release_without_registering_or_switching(self):
        for model in ("rec_model", "conversion_model"):
            for decision in ("keep", "defer"):
                with self.subTest(model=model, decision=decision):
                    spec, policy, worker = self.inputs(model, decision)
                    release = Mock()
                    self.assertEqual(add_model_tasks(model, spec, quality(), policy, worker,
                                                     release_candidate=release), decision)
                    context = worker.train.call_args.args[0]
                    release.assert_called_once_with(context, "synthetic-new")
                    worker.register_candidate.assert_not_called()
                    worker.switch.assert_not_called()

    def test_failed_serving_validation_releases_registered_candidate(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, worker = self.inputs(model)
                worker.serving_validation_passed.return_value = False
                release = Mock()
                result = add_model_tasks(model, spec, quality(), policy, worker, release_candidate=release)
                self.assertEqual(result, "defer")
                worker.register_candidate.assert_called_once()
                release.assert_called_once_with(worker.train.call_args.args[0], "synthetic-new")
                worker.switch.assert_not_called()

    def test_release_failure_is_not_reported_as_success(self):
        spec, policy, worker = self.inputs("rec_model", "defer")
        release = Mock(side_effect=[RuntimeError("registry unavailable"), None])
        with self.assertRaisesRegex(RuntimeError, "registry unavailable"):
            add_model_tasks("rec_model", spec, quality(), policy, worker, release_candidate=release)
        context = worker.train.call_args.args[0]
        self.assertEqual(self.functions["apply"](context, {"decision": "defer", "candidate": "synthetic-new"}), "defer")
        worker.train.assert_called_once()
        worker.switch.assert_not_called()
        self.assertEqual(release.call_count, 2)

    def test_evidence_exception_before_adapter_defers_and_releases_own_candidate(self):
        errors = (FileNotFoundError("missing evidence"), ValueError("checksum differs"),
                  ValueError("different run"), KeyError("online_evidence"),
                  TypeError("malformed evidence"))
        for model in ("rec_model", "conversion_model"):
            for error in errors:
                with self.subTest(model=model, error=str(error)):
                    spec, policy, training = self.inputs(model)
                    training.serving_validation_passed.side_effect = error
                    worker = self.publisher_type(training)
                    publisher = Mock(bucket="test-bucket", registered=model)
                    publisher.current.return_value = {}
                    with patch("ml.trial_registry.candidate_lock") as lock, \
                            patch("mlops.model_versions.configured_publisher", return_value=publisher):
                        self.assertEqual(add_model_tasks(model, spec, quality(), policy, worker,
                            release_candidate=worker.release_candidate), "defer")
                    context = training.train.call_args.args[0]
                    lock.assert_called_once_with("test-bucket", model, context["run_id"])
                    publisher.release_owned_candidate.assert_called_once_with(context["run_id"], "synthetic-new")
                    publisher.change.assert_not_called()
                    training.register_candidate.assert_called_once()
                    training.switch.assert_not_called()
                    training.rollback.assert_not_called()

    def test_evidence_defer_does_not_hide_candidate_release_failure(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, worker = self.inputs(model)
                worker.serving_validation_passed.side_effect = FileNotFoundError("missing evidence")
                release = Mock(side_effect=RuntimeError("registry unavailable"))
                with self.assertRaisesRegex(RuntimeError, "registry unavailable"):
                    add_model_tasks(model, spec, quality(), policy, worker, release_candidate=release)
                release.assert_called_once()
                worker.switch.assert_not_called()

    def test_corrupt_local_registration_defers_and_releases_only_owned_candidate(self):
        from ml.retraining.conversion_worker import ConversionWorker
        from ml.retraining.recommendation_worker import RecommendationWorker

        for model in ("rec_model", "conversion_model"):
            for payload in (b"{", b"\xff", b"[]", b"null"):
                with self.subTest(model=model, payload=payload), TemporaryDirectory() as directory:
                    spec, policy, training = self.inputs(model)
                    root = Path(directory)
                    (root / "registration-result.json").write_bytes(payload)
                    if model == "rec_model":
                        actual = RecommendationWorker(Mock(), root)
                        actual.inputs.live_feature_version.return_value = "live"
                        (root / "publication.json").write_bytes(b'{"feature_version":"live"}')
                    else:
                        actual = object.__new__(ConversionWorker)
                        actual.validation = Mock()
                        actual.validation.live_feature_version.return_value = "live"
                    actual.identity = Mock(return_value=(root, {"input_version": "live"}))
                    training.serving_validation_passed.side_effect = actual.serving_validation_passed
                    worker = self.publisher_type(training)
                    publisher = Mock(bucket="test-bucket", registered=model)
                    publisher.current.return_value = {}
                    with patch("ml.trial_registry.candidate_lock"), \
                            patch("mlops.model_versions.configured_publisher", return_value=publisher):
                        outcome = add_model_tasks(model, spec, quality(), policy, worker,
                                                  release_candidate=worker.release_candidate)
                    self.assertEqual(outcome, "defer")
                    publisher.release_owned_candidate.assert_called_once_with(spec["run_id"], "synthetic-new")
                    publisher.change.assert_not_called()
                    training.serving_validation_passed.assert_called_once()
                    self.assertEqual((root / "registration-result.json").read_bytes(), payload)

    def test_actual_workers_early_runtime_evidence_errors_reach_defer_and_release(self):
        from ml.conversion_model.storage import digest, write_json
        from ml.retraining.conversion_worker import ConversionWorker
        from ml.retraining.recommendation_worker import RecommendationWorker
        from ml.retraining.service_validation import ServiceValidation

        for model in ("rec_model", "conversion_model"):
            for fault in ("missing", "checksum", "different_run", "broken_json", "invalid_utf8"):
                with self.subTest(model=model, fault=fault), TemporaryDirectory() as directory:
                    root = Path(directory)
                    spec, policy, training = self.inputs(model)
                    runtime_path = root / "runtime.json"
                    record = {"run_id": spec["run_id"], "model": model,
                              "current_version": spec["current_version"], "source": "deployed-input-probe",
                              "status": "pass", "live_feature_version": "live-input", "checked_at_utc": "2026-01-01T00:00:00Z"}
                    if fault == "different_run":
                        record["run_id"] = "another-run"
                    write_json(runtime_path, record)
                    if fault in ("broken_json", "invalid_utf8"):
                        # Pin the actual bytes. A matching hash is not a valid service check.
                        runtime_path.write_bytes(b"{" if fault == "broken_json" else b"\xff")
                    checker = ServiceValidation({"online_evidence": {
                        "path": str(runtime_path), "sha256": digest(runtime_path)}})
                    if fault == "missing":
                        runtime_path.unlink()
                    elif fault == "checksum":
                        runtime_path.write_bytes(runtime_path.read_bytes() + b"\n")
                    if model == "conversion_model":
                        actual = object.__new__(ConversionWorker)
                        actual.identity = Mock(return_value=(root, {"input_version": "live-input"}))
                        actual.validation = checker
                    else:
                        actual = object.__new__(RecommendationWorker)
                        actual.identity = Mock(return_value=(root, "training-identity"))
                        (root / "publication.json").write_text(json.dumps({"feature_version": "live-input"}), encoding="utf-8")
                        actual.inputs = Mock()
                        actual.inputs.live_feature_version.side_effect = checker.live_feature_version
                    training.serving_validation_passed.side_effect = actual.serving_validation_passed
                    worker = self.publisher_type(training)
                    publisher = Mock(bucket="test-bucket", registered=model)
                    publisher.current.return_value = {}
                    with patch("ml.trial_registry.candidate_lock"), \
                            patch("mlops.model_versions.configured_publisher", return_value=publisher):
                        self.assertEqual(add_model_tasks(model, spec, quality(), policy, worker,
                            release_candidate=worker.release_candidate), "defer")
                    publisher.release_owned_candidate.assert_called_once_with(spec["run_id"], "synthetic-new")
                    publisher.change.assert_not_called()
                    # Reproduces the failure before adapter entry.
                    self.assertIsNone(checker.last_result)

    def test_unexpected_programming_error_is_not_reclassified_as_evidence_defer(self):
        spec, policy, worker = self.inputs("rec_model")
        worker.serving_validation_passed.side_effect = AssertionError("programming error")
        release = Mock()
        with self.assertRaisesRegex(AssertionError, "programming error"):
            add_model_tasks("rec_model", spec, quality(), policy, worker, release_candidate=release)
        release.assert_not_called()
        worker.switch.assert_not_called()

    def test_apply_retry_does_not_train_or_register_again(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, worker = self.inputs(model)
                worker.switch.side_effect = [RuntimeError("lost publication response"), spec["current_version"]]
                with self.assertRaisesRegex(RuntimeError, "lost publication response"):
                    add_model_tasks(model, spec, quality(), policy, worker)
                context = worker.train.call_args.args[0]
                self.assertEqual(self.functions["apply"](context, {"decision": "candidate", "candidate": "synthetic-new"}), "switched")
                self.assertEqual(self.options["apply"], {"retries": 2, "retry_delay": 10})
                worker.train.assert_called_once()
                worker.register_candidate.assert_called_once()
                worker.rollback.assert_not_called()

    def test_committed_pointer_read_failure_preserves_candidate_until_health_check(self):
        from botocore.exceptions import ReadTimeoutError

        for model in ("rec_model", "conversion_model"):
            for error in (ReadTimeoutError(endpoint_url="https://fixture.invalid"),
                          json.JSONDecodeError("invalid pointer", "{", 1),
                          UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid pointer"),
                          ConnectionError("lost connection"), PermissionError("storage access")):
                with self.subTest(model=model, error=type(error).__name__):
                    spec, policy, training = self.inputs(model)
                    worker = self.publisher_type(training)
                    worker.serving_version_is_healthy = Mock(return_value=True)
                    publisher = Mock()
                    candidate = training.train.return_value
                    intent = {"action": "promote", "run_id": spec["run_id"],
                              "expected": spec["current_version"], "target_version": candidate}
                    committed = {"publication": {"intent": intent}}
                    # Validation and switch read the old pointer. The first apply
                    # loses its response, then the next apply cannot read the pointer.
                    publisher.current.side_effect = [{}, {}, error, committed, committed]
                    publisher.change.side_effect = [ConnectionError("after commit"), None]
                    release = Mock()
                    with patch("mlops.model_versions.configured_publisher", return_value=publisher):
                        with self.assertRaisesRegex(ConnectionError, "after commit"):
                            add_model_tasks(model, spec, quality(), policy, worker, release_candidate=release)
                        context = training.train.call_args.args[0]
                        result = {"decision": "candidate", "candidate": candidate}
                        with self.assertRaises(type(error)):
                            self.functions["apply"](context, result)
                        release.assert_not_called()
                        publisher.change.assert_called_once()
                        worker.serving_version_is_healthy.assert_not_called()
                        self.assertEqual(self.functions["apply"](context, result), "switched")
                    self.assertEqual(publisher.change.call_count, 2)
                    self.assertEqual(*publisher.change.call_args_list)
                    training.train.assert_called_once()
                    training.register_candidate.assert_called_once()
                    training.serving_validation_passed.assert_called_once()
                    worker.serving_version_is_healthy.assert_called_once_with(context, candidate)
                    self.assertEqual(training.published_recommendation_passed.call_count, int(model == "rec_model"))
                    release.assert_not_called()

    def test_retry_after_health_error_uses_existing_infra_rollback_guard(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, training = self.inputs(model)
                worker = self.publisher_type(training)
                worker.serving_version_is_healthy = Mock(
                    side_effect=[RuntimeError("API unavailable"), True, False, True])
                publisher = Mock()
                pointer = {}
                publisher.current.side_effect = lambda: pointer

                def change(action, run_id, expected, **kw):
                    pointer["publication"] = {"intent": {"action": action, "run_id": run_id,
                        "expected": expected, "target_version": kw["target_version"]}}

                publisher.change.side_effect = change
                with patch("mlops.model_versions.configured_publisher", return_value=publisher):
                    with self.assertRaisesRegex(RuntimeError, "API unavailable"):
                        add_model_tasks(model, spec, quality(), policy, worker)
                    context = training.train.call_args.args[0]
                    training.serving_validation_passed.return_value = False
                    self.assertEqual(self.functions["apply"](context, {"decision": "candidate", "candidate": "synthetic-new"}), "rolled_back")
                actions = [call.args[0] for call in publisher.change.call_args_list]
                self.assertEqual(actions, ["promote", "rollback", "rollback"])
                training.train.assert_called_once()
                training.register_candidate.assert_called_once()
                training.serving_validation_passed.assert_called_once()
                self.assertEqual(pointer["publication"]["intent"]["target_version"], spec["current_version"])

    def test_release_uses_existing_infra_lock_and_owner_check(self):
        for model in ("rec_model", "conversion_model"):
            spec, _, training = self.inputs(model)
            publisher = Mock(bucket="synthetic-bucket", registered=model)
            with self.subTest(model=model), patch("ml.trial_registry.candidate_lock") as lock, \
                    patch("mlops.model_versions.configured_publisher", return_value=publisher):
                self.publisher_type(training).release_candidate(spec, "synthetic-new")
                lock.assert_called_once_with("synthetic-bucket", model, spec["run_id"])
                publisher.release_owned_candidate.assert_called_once_with(spec["run_id"], "synthetic-new")


    def test_unconfirmed_rollback_fails_then_retry_confirms_without_repromoting(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, training = self.inputs(model)
                worker = self.publisher_type(training)
                worker.serving_version_is_healthy = Mock(side_effect=[False, False, False, True])
                publisher = Mock()
                pointer = {}
                publisher.current.side_effect = lambda: pointer

                def change(action, run_id, expected, **kw):
                    pointer["publication"] = {"intent": {
                        "action": action, "run_id": run_id,
                        "expected": expected, "target_version": kw["target_version"],
                    }}

                publisher.change.side_effect = change
                with patch("mlops.model_versions.configured_publisher", return_value=publisher):
                    with self.assertRaisesRegex(RuntimeError, "Rollback API"):
                        add_model_tasks(model, spec, quality(), policy, worker)
                    context = training.train.call_args.args[0]
                    result = self.functions["apply"](
                        context, {"decision": "candidate", "candidate": "synthetic-new"})
                self.assertEqual(result, "rolled_back")
                self.assertEqual(
                    [call.args[0] for call in publisher.change.call_args_list],
                    ["promote", "rollback", "rollback"])
                checks = worker.serving_version_is_healthy.call_args_list
                self.assertEqual([call.args[1] for call in checks], [
                    "synthetic-new", spec["current_version"],
                    "synthetic-new", spec["current_version"],
                ])
                self.assertEqual(checks[1].args[0]["current_version"], "synthetic-new")
                self.assertEqual(context["current_version"], spec["current_version"])
                training.train.assert_called_once()
                training.register_candidate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
