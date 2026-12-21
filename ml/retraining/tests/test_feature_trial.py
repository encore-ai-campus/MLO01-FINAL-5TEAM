"""Isolated fixture tests. No registry, database, or live API writes."""

from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ml import trial_registry
from ml.retraining import feature_trial as trial
from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.recommendation_worker import RecommendationWorker
from ml.retraining.service_validation import CheckedRecommendationInputs
from ml.retraining.steps import load_targets
from ml.retraining.tests import test_recommendation_worker as fixtures
from ml.retraining.tests.test_steps import request


RUN = "ml279-trial-fixture"
REGISTRIES = {"rec_model": "rec_recommendation_test_279", "conversion_model": "rec_conversion_test_279"}


class ControlImportTests(unittest.TestCase):
    def test_control_import_without_training_modules(self):
        # The DAG processor ships only the graph and its lightweight dependencies.
        # A fresh interpreter keeps the worker imports above out of the module cache.
        with TemporaryDirectory() as directory:
            package = Path(directory) / "ml" / "retraining"
            package.mkdir(parents=True)
            for module in ("airflow_tasks", "resource_usage", "steps"):
                shutil.copyfile(Path(__file__).resolve().parents[1] / f"{module}.py", package / f"{module}.py")
            probe = """
import sys
sys.path.insert(0, ".")
from ml.retraining.airflow_tasks import add_model_tasks, isolated_run
try:
    isolated_run("ml279-trial-fixture")
except ModuleNotFoundError as exc:
    if exc.name != "ml.retraining.feature_trial":
        raise
else:
    raise AssertionError("Missing trial guard must stop worker execution")
"""
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", probe],
                                    cwd=directory, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


class FeatureTrialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"MODEL_BUCKET": "sandbox", "MODEL_PREFIX": "tests/" + RUN,
                                                "ML_FEATURE_TRIAL_RUN_ID": RUN}))
        self.enterContext(patch.multiple(trial_registry, FEATURE_TRIAL_RUN=RUN, REGISTRY_NAMES=REGISTRIES,
                                        MODEL_KEYS={v: k for k, v in REGISTRIES.items()}))
        self.context = {**request("rec_model"), "run_id": RUN, "targets": load_targets()}

    def test_reserved_id_and_trusted_worker_must_match(self):
        self.assertTrue(trial.isolated_run(RUN))
        with self.assertRaises(ValueError):
            trial.isolated_run("regular-run")
        for key in ("ML_FEATURE_TRIAL_RUN_ID", "MODEL_PREFIX", "MODEL_BUCKET"):
            with patch.dict(os.environ), self.assertRaises(ValueError):
                del os.environ[key]
                trial.isolated_run(RUN)
        with patch.dict(os.environ, ML_RECOMMENDATION_EVALUATION_RESUME_SPEC="old"), self.assertRaises(ValueError):
            trial.isolated_run(RUN)
        with patch.dict(os.environ), patch.object(trial_registry, "FEATURE_TRIAL_RUN", None):
            del os.environ["ML_FEATURE_TRIAL_RUN_ID"]
            self.assertFalse(trial.isolated_run("ml279-service-validation-20261209-v3"))
            with self.assertRaises(ValueError):
                trial.isolated_run(RUN)
        with patch.dict(trial_registry.REGISTRY_NAMES, rec_model="rec_recommendation"), self.assertRaises(ValueError):
            trial.isolated_run(RUN)
        for prefix in ("trials/" + RUN, "other/../" + RUN, "models"):
            with patch.dict(os.environ, MODEL_PREFIX=prefix), self.assertRaises(ValueError):
                trial.isolated_run(RUN)

    def test_baseline_and_release_registry_required_before_training(self):
        for model, registry in REGISTRIES.items():
            context = {**self.context, "model": model}
            pointer = {model + "_version": context["current_version"],
                       "settings": {"feature_schema_version": trial.definition()["base"]}}
            publisher = Mock(registered=registry)
            publisher.current.return_value = pointer
            record = SimpleNamespace(aliases={}, tags={})
            publisher.registry.get_registered_model.return_value = record
            with patch("mlops.model_versions.configured_publisher", return_value=publisher):
                trial.check_baseline(context)
                with patch.dict(record.aliases, production="1"), self.assertRaises(ValueError):
                    trial.check_baseline(context)
                with patch.dict(record.aliases, candidate="2"):
                    version = publisher.registry.get_model_version.return_value
                    version.tags = {"trial_id": RUN}
                    trial.check_baseline(context)
                    version.tags = {"trial_id": "ml279-other"}
                    with self.assertRaises(ValueError):
                        trial.check_baseline(context)
                with patch.dict(pointer, {model + "_version": "unrelated"}), self.assertRaises(ValueError):
                    trial.check_baseline(context)
                pointer["publication"] = {"intent": {"run_id": RUN}}
                with self.assertRaises(ValueError):
                    trial.check_baseline(context)
                publisher.current.side_effect = FileNotFoundError()
                with self.assertRaises(FileNotFoundError):
                    trial.check_baseline(context)
                publisher.change.assert_not_called()

    def test_mismatched_registry_stops_before_writes(self):
        client = Mock()
        for run, bucket in ((RUN, "other"), ("other", "sandbox"), (RUN, "sandbox")):
            with self.assertRaises(ValueError):
                trial_registry.register_trial(Mock(), bucket, run, client, "1", "rec_model", self.root, {}, shared=True)
        with patch.dict(os.environ), patch.object(trial_registry, "FEATURE_TRIAL_RUN", None):
            del os.environ["ML_FEATURE_TRIAL_RUN_ID"]
            with self.assertRaises(ValueError):
                trial_registry.register_trial(Mock(), "sandbox", "normal", client, "1", "rec_model", self.root,
                                              {"feature_trial": trial.definition()}, shared=True)
        client.create_registered_model.assert_not_called()

    def test_conversion_and_recommendation_switch_blocked_even_if_gate_bypassed(self):
        tasks = {}

        def task(fn=None, **kwargs):
            def wrap(f):
                tasks[f.__name__] = f
                return lambda *args: None
            return wrap(fn) if fn is not None else wrap

        sdk = SimpleNamespace(task=task, task_group=lambda **kw: lambda f: f, get_current_context=Mock())
        for model in REGISTRIES:
            worker, release = Mock(), Mock()
            ctx = {**self.context, "model": model}
            with patch.dict(sys.modules, {"airflow.sdk": sdk}):
                add_model_tasks(model, None, None, None, worker, release_candidate=release)
            outcome = {"decision": "candidate", "candidate": "trial-1"}
            worker.serving_validation_passed.return_value = True
            with redirect_stdout(io.StringIO()) as log:
                self.assertEqual(tasks["apply"](ctx, outcome), "defer")
            self.assertIn("trial_switch_blocked", log.getvalue())
            self.assertNotIn("feature_definition_mismatch", log.getvalue())
            worker.switch.assert_not_called()
            release.assert_called_once_with(ctx, "trial-1")
            for name, args in (("prepare", ()), ("relations", ({},)), ("train", ({}, None)),
                               ("compare", ("trial-1",)), ("register", (outcome,)), ("apply", (outcome,))):
                if model == "conversion_model" and name == "relations":
                    continue
                with self.subTest(model=model, stage=name), self.assertRaises(ValueError):
                    tasks[name]({**ctx, "run_id": "other"}, *args)
            worker.training_input.assert_not_called()
            worker.register_candidate.assert_not_called()
            release.assert_called_once()

    def test_transform_preserves_original_and_rejects_invalid_counts(self):
        from ml.retraining.recommendation_stages import reconstructed_query
        source = fixtures.WorkerInputs()
        q = source.query(1, source.split, "rel-new")
        col = source.names.index("session_views")
        with self.assertRaisesRegex(ValueError, "did not change"):
            trial.training_arm([reconstructed_query(q, "dev")], source.names)
        q["features"][0, col] = np.log1p(4)
        x = q["features"].copy()
        y = trial.transformed(q, source.names)["features"]
        self.assertEqual(y[0, col], 2)
        np.testing.assert_array_equal(x, q["features"])
        self.assertEqual(np.count_nonzero(y != x), 1)
        for bad in (-1, 0.4, np.inf, np.nan, np.log1p(1000000000)):
            q["features"][0, col] = bad
            with self.assertRaises(ValueError):
                trial.transformed(q, source.names)

    def test_candidate_only_training_scoring_retry_and_service_gate(self):
        from dataclasses import replace
        from ml.rec_model.hybrid_replay import score_hybrid
        source = fixtures.WorkerInputs()
        from ml.rec_model.price_inputs.team_training import prepare_team_training_request
        query = source.query

        def with_view(user, ts, relation):
            q = query(user, ts, relation)
            evidence = q["team_input"]
            rows = evidence["rows"]
            event, session = rows.pop()
            rows.extend([(replace(event, event_id=f"view-{user}", ts=ts - 1, item=30, price=30., action=0), session),
                         (replace(event, row_no=5), session)])
            _, computed = prepare_team_training_request(rows, event.event_id, source.cfg, evidence["neighbors"],
                                                        browser_purchases=(), interest_batches=())
            state = source.state(source.cfg)
            for item, _ in rows:
                state.observe(item)
            source.attach(state, rows[-1][0], computed)
            return {**q, **computed}

        source.query = with_view
        spec = trial.definition()
        worker = RecommendationWorker(source, self.root, repeats=10)
        with self.assertRaisesRegex(ValueError, "manifest"):
            worker.training_input(self.context)
        source.metadata["feature_version"] = spec["version"]
        selected = worker.training_input(self.context)
        with patch("ml.retraining.retry_policy.load_verified_export",
                   side_effect=lambda p: fixtures.RecommendationWorkerTests.ready(
                       SimpleNamespace(context=self.context, source=source), None, p)):
            relation = worker.build_relations(self.context, selected)
        version = worker.train(self.context, selected, relation)
        self.assertEqual(worker.train(self.context, selected, relation), version)
        root = worker.directory(self.context)
        trained = json.loads((root / "candidate/training.json").read_bytes())
        self.assertEqual(trained["feature_trial"], spec)
        for name in ("trial_training", "trial_validation"):
            self.assertGreater(trained[name]["changed_groups"], 0)
        with patch("ml.rec_model.hybrid_replay.score_hybrid", wraps=score_hybrid) as score:
            report = worker.compare(self.context, version)
            self.assertEqual(report, worker.compare(self.context, version))
        self.assertEqual(score.call_count, 4)
        col = source.names.index("session_views")
        for call in score.call_args_list:
            self.assertIn(1., call.args[1]["features"][:, col])
        with self.assertRaisesRegex(ValueError, "eligible"):
            worker.registration_inputs(self.context, version)
        # Emulate only the registered pointer for this gate test; the tiny fixture is not eligible.
        self.check_gate(root, source, trained, version, spec)
        check = root / "evaluation/verification.json"
        body = json.loads(check.read_bytes())
        body["binding"]["trial_features_sha256"] = "0" * 64
        check.write_text(json.dumps(body), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "evaluation"):
            worker.compare(self.context, version)

    def check_gate(self, root, source, trained, version, spec):
        def save(name, body):
            path = root / name
            data = json.dumps(body).encode()
            path.write_bytes(data)
            return {"path": str(path), "sha256": sha256(data).hexdigest()}

        base = spec["base"]
        current = self.context["current_version"]
        runtime = {"run_id": RUN, "model": "rec_model", "live_feature_version": base,
                   "current_version": current, "source": "deployed-input-probe", "status": "pass",
                   "checked_at_utc": "2020-01-01T00:00:00Z"}
        probe = {"model": "rec_model", "run_id": RUN, "feature_version": base,
                 "post_switch_request": {"page": "home", "pending": False, "replay_status": "no_replay",
                   "raw_session_id": "fixture", "last_action_position": {"run_id": None, "partition": 0, "offset": 0}}}
        settings = {"online_evidence": save("runtime.json", runtime), "probe_inputs": save("probe.json", probe)}
        source.spec = {"service_validation": settings}
        source.bound, source.verify_inputs = Mock(), Mock()
        checked = CheckedRecommendationInputs(source)
        worker = RecommendationWorker(checked, self.root)
        pointer = {"rec_model_version": version, "bundle_key": "trial/manifest.json", "bundle_sha256": "b"*64,
                   "mlflow_version": "1", "mlflow_model": REGISTRIES["rec_model"],
                   "settings": {"ranker_version": trained["ranker_sha256"], "retriever_version": "rel-new",
                                "feature_schema_version": spec["version"]}}
        save("registration-result.json", {**pointer, "alias": "candidate"})
        publisher = Mock(registered=REGISTRIES["rec_model"])
        publisher.verified_candidate.return_value = pointer
        meta = {"rec_model_version": current, "bundle_sha256": "a"*64}
        publisher.current.return_value = {**meta, "settings": {"feature_schema_version": base}}
        checked.validation._publisher = publisher
        checked.validation._metadata = lambda: meta
        with redirect_stdout(io.StringIO()) as log:
            self.assertFalse(worker.serving_validation_passed(self.context, version))
        self.assertIn("feature_definition_mismatch", log.getvalue())
        self.assertEqual(checked.validation.last_result["live_feature_version"], base)
        with patch.dict(self.context, code_version=None), patch.dict(os.environ, ML_TRAINING_GIT_COMMIT="a"*40):
            trial.verify_registration(self.context, root, trained["candidate_version"], pointer | {"alias": "candidate"},
                                      source.metadata)
        publisher.check_bundle.assert_not_called()
        publisher.current.return_value["settings"]["feature_schema_version"] = "unexpected"
        with redirect_stdout(io.StringIO()) as log:
            self.assertFalse(worker.serving_validation_passed(self.context, version))
        self.assertNotIn("feature_definition_mismatch", log.getvalue())
        (root / "registration-result.json").unlink()
        with self.assertRaises(FileNotFoundError):
            worker.serving_validation_passed(self.context, version)
