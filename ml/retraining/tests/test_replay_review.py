"""Synthetic inputs, local audit store and real worker preflight. No model writes."""
import json
import os
import unittest
from unittest.mock import patch

from ml.retraining.tests import test_cutoff_inputs


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.case = test_cutoff_inputs.CutoffInputsTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.dict(os.environ, MODEL_BUCKET="fixture", MODEL_PREFIX="trial"))
        from datetime import datetime, timedelta, timezone
        from mlops.replay_clock import ReplaySchedule
        self.case.source["mode"] = "demo"
        self.request = self.case.request()
        self.schedule = ReplaySchedule(self.request["replay_run_id"], datetime(2019, 10, 27, tzinfo=timezone.utc),
                                       timedelta(hours=6))
        _, _, self.store = self.case.request(raw=True)
        self.key = "trial/{}/training-cutoffs/2019-10-27T00:00:00+00:00.json"

    def review(self):
        from ml.retraining.replay_review import review_first_cutoff
        before = dict(self.store.objects)
        try:
            return review_first_cutoff(self.request, self.store, self.schedule)
        finally:
            self.assertEqual(self.store.objects, before)
            self.case.train.assert_not_called()

    def legacy(self, model):
        key = self.key.format(model)
        self.store.objects["fixture", key] = json.dumps({
            "request": {"model": model, "cutoff_utc": self.request["cutoff_utc"], "run_id": "old"},
            "selection": {}}).encode()

    def test_absent_claims_need_no_approval(self):
        result = self.review()
        self.assertTrue(result["ready"])
        self.assertEqual({item["status"] for item in result["models"].values()}, {"new"})

    def test_legacy_preview_and_independent_approval_for_both_models(self):
        from ml.conversion_model.models.logistic.bundle_registry import encode
        for model in self.request["models"]:
            self.legacy(model)
        pending = self.review()
        self.assertFalse(pending["ready"])
        for model, part in pending["models"].items():
            self.assertEqual(part["status"], "review_required")
            self.assertEqual(part["prepared"]["request"]["model"], model)
            self.assertIn("selection", part["prepared"])
            self.store.objects["fixture", part["plan"]["key"]] = encode(part["plan"]["approval"])
        verified = self.review()
        self.assertTrue(verified["ready"])
        self.assertEqual({item["status"] for item in verified["models"].values()}, {"approved"})

    def test_wrong_approval_rejected(self):
        self.legacy("rec_model")
        part = self.review()["models"]["rec_model"]
        self.store.objects["fixture", part["plan"]["key"]] = b"{}"
        with self.assertRaisesRegex(ValueError, "approval"):
            self.review()

    def test_prior_owner_is_not_a_new_replay(self):
        key = self.key.format("rec_model")
        base, filename = key.rsplit("/", 1)
        replay = self.request["replay_run_id"]
        self.store.objects["fixture", f"{base}/replays/{replay}/{filename}"] = b"{}"
        with self.assertRaisesRegex(ValueError, "claim"):
            self.review()

    def test_wrong_input_hash_never_approves(self):
        self.request["input_check"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.review()

    def test_non_initial_request_is_rejected(self):
        self.request["previous_cutoff_utc"] = "2019-10-26T18:00:00Z"
        with self.assertRaisesRegex(ValueError, "first"):
            self.review()

    def test_preview_matches_existing_cli_without_publication(self):
        import io
        import sys
        from contextlib import redirect_stdout
        from unittest.mock import Mock
        from ml.retraining.replay_approval import main

        for model in self.request["models"]:
            self.legacy(model)
        before = dict(self.store.objects)
        review = self.review()
        for model, part in review["models"].items():
            evidence = self.case.root / (model + "-prepared.json")
            evidence.write_bytes(json.dumps(part["prepared"]).encode())
            output = io.StringIO()
            with patch.dict(sys.modules, boto3=Mock(client=Mock(return_value=self.store))), redirect_stdout(output):
                main(["--legacy-key", self.key.format(model), "--prepared", str(evidence),
                      "--run-id", self.request["run_id"], "--replay-run-id", self.request["replay_run_id"]])
            result = json.loads(output.getvalue())
            self.assertEqual(result["review_sha256"], part["review_sha256"])
            self.assertEqual(result["status"], "preview")
        self.assertEqual(before, self.store.objects)

    def test_permission_error_is_not_an_absent_record(self):
        from botocore.exceptions import ClientError
        lookup = self.store.get_object

        def denied(**params):
            if "training-cutoffs" in params["Key"]:
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
            return lookup(**params)

        with patch.object(self.store, "get_object", side_effect=denied), self.assertRaises(ClientError):
            self.review()

    def test_cannot_preview_a_different_schedule(self):
        from dataclasses import replace
        self.schedule = replace(self.schedule, run="other")
        with self.assertRaisesRegex(ValueError, "replay"):
            self.review()
