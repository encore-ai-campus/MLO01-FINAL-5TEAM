"""Check ML task calls against the infra publisher; external services are mocked."""

import importlib
import sys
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
        worker.switch.return_value = spec["current_version"]
        return spec, policy, worker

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

    def test_retry_after_health_error_uses_existing_infra_rollback_guard(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                spec, policy, training = self.inputs(model)
                worker = self.publisher_type(training)
                worker.serving_version_is_healthy = Mock(side_effect=[RuntimeError("API unavailable"), False])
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


if __name__ == "__main__":
    unittest.main()
