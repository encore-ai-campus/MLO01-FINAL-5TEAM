"""Pre-trigger contract tests. ML owns file checks and the frozen evidence."""

from copy import deepcopy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import request
from mlops.replay_training import validate_request


class ReplayRequestTests(unittest.TestCase):
    def setUp(self):
        self.checked_pair = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "ml.retraining.cutoff_inputs": SimpleNamespace(checked_pair=self.checked_pair),
        }))
        self.spec = request("rec_model")
        del self.spec["model"]
        version = self.spec.pop("current_version")
        models = ("conversion_model", "rec_model")
        self.spec.update(
            replay_run_id="demo-1", audit_attempt=1, input_mode="cutoff_manifests",
            models={name: {"current_version": version} for name in models},
            input_manifests={name: {"path": f"/{name}.json", "sha256": "a" * 64} for name in models},
            input_check={"path": "/check.json", "sha256": "b" * 64},
        )
        self.due = {"replay_run_id": "demo-1", "cutoff_utc": "2019-11-15T00:00:00+00:00"}

    def test_preserves_the_checked_request_for_the_same_utc_instant(self):
        before = deepcopy(self.spec)
        self.assertEqual(validate_request(self.spec, **self.due), before)
        self.checked_pair.assert_called_once_with(before, targets=load_targets())

    def test_rejects_other_replay_cutoff_or_manual_inputs_before_file_checks(self):
        for changes in (
            {"replay_run_id": "demo-2"}, {"cutoff_utc": "2019-11-15T06:00:00Z"},
            {"run_id": "../other"}, {"run_id": "demo-1"}, {"mode": "normal"}, {"trigger": "manual"},
            {"evaluation_mode": "fixed_official"}, {"input_mode": None}, {"input_check": None},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_request({**self.spec, **changes}, **self.due)
        self.checked_pair.assert_not_called()

    def test_partial_pair_or_overridden_identity_stops_both_models(self):
        for key in ("models", "input_manifests"):
            for model in self.spec[key]:
                incomplete = deepcopy(self.spec)
                del incomplete[key][model]
                with self.subTest(key=key, model=model), self.assertRaises(ValueError):
                    validate_request(incomplete, **self.due)
        self.spec["models"]["rec_model"]["cutoff_utc"] = "2019-11-15T06:00:00Z"
        with self.assertRaises(ValueError):
            validate_request(self.spec, **self.due)
        self.checked_pair.assert_not_called()

    def test_missing_artifact_or_failed_ml_check_never_returns_a_request(self):
        for error in (FileNotFoundError("check.json"), ValueError("checksum differs")):
            self.checked_pair.side_effect = error
            with self.subTest(error=error), self.assertRaises(type(error)):
                validate_request(self.spec, **self.due)
