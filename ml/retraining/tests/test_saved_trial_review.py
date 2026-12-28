"""Isolated, synthetic boundary tests. No model fitting or remote clients."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ml import trial_registry
from ml.retraining import saved_trial_review as review
from ml.retraining.evaluation_provenance import input_commit
from ml.retraining.service_validation import CheckedRecommendationInputs


class SavedTrialReviewTests(unittest.TestCase):
    def setUp(self):
        run = "ml279-trial-fixture"
        names = {"rec_model": review.REGISTRY, "conversion_model": "rec_conversion_test_279"}
        self.enterContext(patch.dict(os.environ, ML_FEATURE_TRIAL_RUN_ID=run,
                                    MODEL_BUCKET="team5-ml-trial-279", MODEL_PREFIX="models/" + run))
        self.enterContext(patch.multiple(trial_registry, FEATURE_TRIAL_RUN=run,
                                        REGISTRY_NAMES=names, MODEL_KEYS={v: k for k, v in names.items()}))
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / run / "rec_model"
        files = {}
        for key in ("candidate-id.json", "candidate/ranker.txt", "candidate/training.json", "comparison.json",
                    "publication.json", "request.json", "relation-source.json", "relation.json",
                    "relations/result.json", "selection.json"):
            path = self.root / key
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"fixture")
            files[key] = sha256(path.read_bytes()).hexdigest()
        self.baseline = {key: {key + "_version": "v1", "bundle_sha256": "1" * 64} for key in names}
        self.context = dict(run_id=run, model="rec_model", code_version="a" * 40, targets={})
        request = json.dumps(self.context).encode()
        (self.root / "request.json").write_bytes(request)
        files["request.json"] = sha256(request).hexdigest()
        self.execution = review.TrialExecution("review-fixture", {"sha256": "c" * 64})
        self.checks = review.ServiceChecks(Mock(spec=CheckedRecommendationInputs), lambda: self.baseline)
        self.plan = dict(source_run=run, test_only=True, actual_registration=False, allow_switch=False,
                         original_decision="keep", required_result=review.EXPECTED, trial_model=review.REGISTRY,
                         training_files=files, baseline_history=self.baseline, source_commit=self.context["code_version"])

    def args(self, **changes):
        raw = json.dumps({**self.plan, **changes}).encode()
        return self.root, raw, sha256(raw).hexdigest()

    def test_source_is_read_only_and_cannot_be_the_destination(self):
        self.assertEqual(review.original(*self.args()), self.plan)
        with self.assertRaisesRegex(ValueError, "separate empty"):
            review._prepare(review.TrialSource(*self.args()), self.root, {})
        self.assertEqual(review.original(*self.args()), self.plan)

    def test_trial_scope_cannot_be_widened(self):
        for key, value in (("trial_model", "rec_recommendation"), ("test_only", False), ("allow_switch", True),
                           ("original_decision", "candidate"), ("actual_registration", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                review.original(*self.args(**{key: value}))

    def test_checksum_and_contents_are_required(self):
        root, raw, digest = self.args()
        with self.assertRaisesRegex(ValueError, "Changed review"):
            review.original(root, raw + b" ", digest)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            review.original(*self.args(training_files={}))
        (root / "comparison.json").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Changed original"):
            review.original(root, raw, digest)

    def test_changed_api_or_production_alias_stops_before_registry_read(self):
        registry = Mock()
        for snapshot in ({}, self.baseline):
            with self.subTest(snapshot=snapshot), self.assertRaisesRegex(ValueError, "API baseline|alias"):
                checks = review.ServiceChecks(Mock(spec=CheckedRecommendationInputs), lambda: snapshot)
                review._inspect(review.TrialSource(*self.args()), {"production_before": "1"},
                                registry, checks, (self.baseline, {}))
        registry.get_registered_model.assert_not_called()

    def test_saved_read_is_scoped_to_original_request_and_verified_image(self):
        source = review.TrialSource(*self.args())
        with patch.dict(os.environ, ML_TRAINING_GIT_COMMIT="b" * 40), \
                patch.object(review, "_dependencies"), patch.object(review, "_check_bindings"), \
                patch.object(review, "_execution_code", return_value="b" * 40) as code:
            with self.assertRaisesRegex(ValueError, "worker image"):
                input_commit(self.context)
            with review._verified(source, self.execution, self.checks) as info:
                self.assertEqual(input_commit(self.context), "a" * 40)
                self.assertEqual(info["inspection_commit"], "b" * 40)
                with self.assertRaisesRegex(ValueError, "Historical input"):
                    input_commit({**self.context, "run_id": "another"})
            self.assertEqual(code.call_count, 2)
            with self.assertRaisesRegex(ValueError, "worker image"):
                input_commit(self.context)

    def test_changed_worker_receipt_or_reused_run_cannot_finish(self):
        source = review.TrialSource(*self.args())
        for wrong in ("", self.context["run_id"], "../trial", "run\n"):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "distinct"):
                review.registration_arguments(source, self.execution._replace(execution_id=wrong), self.root, self.checks)
        with patch.dict(os.environ, ML_TRAINING_GIT_COMMIT="b" * 40), patch.object(review, "_dependencies"), \
                patch.object(review, "_check_bindings"), patch.object(review, "_execution_code",
                                                                      side_effect=["b" * 40, "c" * 40]):
            with self.assertRaisesRegex(ValueError, "Inspection code changed"):
                with review._verified(source, self.execution, self.checks):
                    pass

    def test_missing_or_corrupt_receipt_never_reaches_registration_inputs(self):
        path = self.root.parent / "code.json"
        path.write_bytes(b"{}")
        execution = self.execution._replace(code_receipt={"path": str(path), "sha256": "c" * 64})
        with patch.object(review, "_dependencies"), patch.object(review, "_prepare") as build:
            with self.assertRaisesRegex(ValueError, "checksum"):
                review.registration_arguments(review.TrialSource(*self.args()), execution, self.root, self.checks)
            build.assert_not_called()

    def test_invalid_api_baseline_is_not_a_deferral(self):
        self.baseline["conversion_model"]["bundle_sha256"] = ""
        with self.assertRaisesRegex(ValueError, "Invalid API baseline"):
            review._baseline(self.plan, self.baseline)

    def test_manifest_and_probe_hashes_are_bound_before_use(self):
        inputs = self.checks.inputs
        path = self.root / "request.json"
        inputs.source = Mock(path=path, checksum="0" * 64)
        inputs.validation = Mock(settings={"probe_inputs": {"sha256": "c" * 64}})
        self.context["ml_input_binding"] = {"manifest": {"path": str(path), "sha256": "a" * 64}}
        self.plan["original_inputs"] = {"recommendation.review.json": "a" * 64,
                                        "evidence/rec_model-inputs.json": "b" * 64}
        with self.assertRaisesRegex(ValueError, "recommendation manifest"):
            review._check_bindings(self.plan, self.context, self.checks)
        inputs.source.checksum = "a" * 64
        with self.assertRaisesRegex(ValueError, "service input"):
            review._check_bindings(self.plan, self.context, self.checks)
        inputs.source.verify_inputs.assert_not_called()
