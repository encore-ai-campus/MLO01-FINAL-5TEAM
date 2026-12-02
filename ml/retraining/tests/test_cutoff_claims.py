"""Exercise the real immutable writer through the ML gate; no remote services."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
import os
import sys
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from ml.retraining.airflow_tasks import add_model_tasks, claim_training_cutoff
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import quality, request, selection


class ConditionalObjects:
    """Emulate only the conditional S3 operations used by the existing put_once."""
    exceptions = SimpleNamespace(ClientError=ClientError)

    def __init__(self):
        self.objects = {}
        self.lock = Lock()

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch):
        assert IfNoneMatch == "*"
        with self.lock:
            if (Bucket, Key) in self.objects:
                raise ClientError({"Error": {"Code": "PreconditionFailed"},
                                   "ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject")
            self.objects[Bucket, Key] = bytes(Body)

    def get_object(self, *, Bucket, Key):
        with self.lock:
            return {"Body": io.BytesIO(self.objects[Bucket, Key]), "ETag": '"test"'}


class CutoffClaimsTests(unittest.TestCase):
    def setUp(self):
        self.objects = ConditionalObjects()
        self.enterContext(patch.dict(os.environ, {"MODEL_BUCKET": "synthetic", "MODEL_PREFIX": "models"}))
        self.client = self.enterContext(patch("boto3.client", return_value=self.objects))

    def graph(self, model):
        functions = {}
        def task(fn=None, **options):
            def decorate(f):
                functions[f.__name__] = f
                return lambda *args: None
            return decorate(fn) if fn is not None else decorate
        sdk = SimpleNamespace(task=task, task_group=lambda **kw: lambda f: f,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        worker = Mock()
        worker.training_input.side_effect = selection
        with patch.dict(sys.modules, {"airflow.sdk": sdk}):
            add_model_tasks(model, None, None, None, worker)
        return functions, worker, sdk

    def prepare(self, model, run_id, cutoff="2019-11-15T00:00:00Z"):
        functions, worker, sdk = self.graph(model)
        spec = {**request(model), "run_id": run_id, "cutoff_utc": cutoff,
                "previous_cutoff_utc": None,
                "evaluation_period_utc": ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]}
        with patch.dict(sys.modules, {"airflow.sdk": sdk}):
            context = functions["gate"](spec, {**quality(), "run_id": run_id}, load_targets())
        functions["prepare"](context)
        worker.train.assert_not_called()
        worker.build_relations.assert_not_called()
        return context

    def test_same_cutoff_new_run_rejected_for_each_model_before_relations_or_fit(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                self.prepare(model, "first")
                before = dict(self.objects.objects)
                with self.assertRaisesRegex(ValueError, "Existing S3 object differs"):
                    self.prepare(model, "second")
                self.assertEqual(self.objects.objects, before)

    def test_same_run_retry_and_equivalent_utc_spelling_reuse_same_claim(self):
        context = self.prepare("rec_model", "first")
        before = dict(self.objects.objects)
        self.prepare("rec_model", "first", "2019-11-15T00:00:00+00:00")
        self.assertEqual(self.objects.objects, before)
        record = json.loads(next(iter(before.values())))
        self.assertEqual(record["request"]["run_id"], context["run_id"])
        self.assertEqual(record["selection"]["delta_versions"], context["delta_versions"])

    def test_different_model_or_later_cutoff_is_independent(self):
        self.prepare("rec_model", "first")
        self.prepare("conversion_model", "first")
        self.prepare("rec_model", "next", "2019-11-15T06:00:00Z")
        self.assertEqual(len(self.objects.objects), 3)

    def test_same_owner_cannot_change_input_or_code_at_claimed_cutoff(self):
        context = self.prepare("rec_model", "first")
        selected = selection(context)
        for field, value in (("snapshot_id", "new"), ("sample_version", "other"),
                             ("code_version", "b" * 40), ("current_version", "another")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                claim_training_cutoff({**context, field: value}, selected)
        changed = deepcopy(selected)
        changed["delta_versions"]["silver_behavior"] += 1
        with self.assertRaises(ValueError):
            claim_training_cutoff(context, changed)

    def test_competing_run_ids_leave_one_immutable_owner(self):
        def claim(n):
            context = {**request("rec_model"), "run_id": f"run-{n}"}
            try:
                claim_training_cutoff(context, selection(context))
                return n
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            winners = [v for v in pool.map(claim, range(16)) if v is not None]
        self.assertEqual(len(winners), 1)
        record = json.loads(next(iter(self.objects.objects.values())))
        self.assertEqual(record["request"]["run_id"], f"run-{winners[0]}")

    def test_write_succeeded_but_response_lost_reuses_owner_on_same_run_retry(self):
        original = self.objects.put_object
        def lose_response(**kwargs):
            original(**kwargs)
            raise ConnectionError("lost response")
        with patch.object(self.objects, "put_object", side_effect=lose_response):
            with self.assertRaises(ConnectionError):
                self.prepare("rec_model", "first")
        self.prepare("rec_model", "first")
        with self.assertRaises(ValueError):
            self.prepare("rec_model", "second")

    def test_failed_audit_or_selection_does_not_claim_or_fit(self):
        for model in ("rec_model", "conversion_model"):
            functions, worker, sdk = self.graph(model)
            spec = {**request(model), "evaluation_period_utc": ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]}
            with patch.dict(sys.modules, {"airflow.sdk": sdk}):
                with self.assertRaises(ValueError):
                    functions["gate"](spec, {**quality(), "delta_versions": {}}, load_targets())
            context = {**spec, "targets": load_targets()}
            worker.training_input.side_effect = lambda c: {**selection(c), "sample_bps": 1000}
            with self.assertRaises(ValueError):
                functions["prepare"](context)
            worker.train.assert_not_called()
            worker.build_relations.assert_not_called()
        self.client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
