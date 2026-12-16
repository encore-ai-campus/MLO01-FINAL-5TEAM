"""Exercise the real immutable writer through the ML gate; no remote services."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from hashlib import sha256
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from ml.retraining.airflow_tasks import add_model_tasks, claim_training_cutoff
from ml.retraining.steps import load_targets, run_inputs, utc, validate_training_input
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
            if (Bucket, Key) not in self.objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"},
                                   "ResponseMetadata": {"HTTPStatusCode": 404}}, "GetObject")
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

    def replay_claim(self, replay, run_id, model="rec_model", **changes):
        context = {**request(model), "run_id": run_id, "replay_run_id": replay,
                   "previous_cutoff_utc": None, **changes}
        selected = {**selection(context), "replay_run_id": replay}
        validate_training_input(context, selected)
        claim_training_cutoff(context, selected)
        return context, selected

    def test_replay_restart_preserves_previous_claim_for_both_models(self):
        for model in ("rec_model", "conversion_model"):
            self.replay_claim("rehearsal", "first", model)
            before = dict(self.objects.objects)
            self.replay_claim("demo", "second", model)
            self.assertTrue(all(self.objects.objects[k] == v for k, v in before.items()))
            with self.assertRaises(ValueError):
                self.replay_claim("demo", "third", model)
        self.assertEqual(len(self.objects.objects), 6)
        self.assertTrue(all("/training-cutoffs/" in key for _, key in self.objects.objects))

    def test_scoped_retry_reuses_claim_and_rejects_changed_input(self):
        context, selected = self.replay_claim("demo", "first")
        before = dict(self.objects.objects)
        self.replay_claim("demo", "first", cutoff_utc="2019-11-15T00:00:00+00:00")
        self.assertEqual(self.objects.objects, before)
        for key, value in (("code_version", "b" * 40), ("snapshot_id", "changed"),
                           ("sample_version", "changed"), ("current_version", "changed")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                claim_training_cutoff({**context, key: value}, selected)
        with self.assertRaises(ValueError):
            claim_training_cutoff(context, {**selected, "last_training_event_utc": "2019-11-13T00:00:00Z"})
        self.assertEqual(self.objects.objects, before)

    def test_missing_or_mismatched_replay_evidence_stops_before_write(self):
        for requested, supplied in (("demo", None), (None, "demo"), ("demo", "other"),
                                    ("../demo", "../demo"), ("", ""), (None, None)):
            with self.subTest(requested=requested, supplied=supplied):
                context = {**request("rec_model"), "replay_run_id": requested}
                selected = {**selection(context), "replay_run_id": supplied}
                with self.assertRaisesRegex(ValueError, "replay_run_id"):
                    validate_training_input(context, selected)
                with self.assertRaisesRegex(ValueError, "replay_run_id"):
                    claim_training_cutoff(context, selected)
        self.client.assert_not_called()

    def test_legacy_claim_cannot_be_bypassed_by_adding_replay_identity(self):
        self.prepare("rec_model", "legacy")
        before = dict(self.objects.objects)
        with self.assertRaises(ValueError):
            self.replay_claim("new", "new")
        self.assertEqual(self.objects.objects, before)

    def authorized_legacy_replay(self, model="rec_model"):
        from ml.conversion_model.models.logistic.bundle_registry import encode
        legacy = self.prepare(model, "legacy")
        context = {**deepcopy(legacy), "run_id": "approved", "replay_run_id": "demo"}
        selected = {**selection(context), "replay_run_id": "demo"}
        cutoff = utc(context["cutoff_utc"]).isoformat()
        key = f"models/{model}/training-cutoffs/{cutoff}.json"
        raw = self.objects.objects[("synthetic", key)]
        frozen = {**context, "cutoff_utc": cutoff}
        approval = {"format": "legacy-replay-approval-v1", "legacy_key": key,
                    "legacy_sha256": sha256(raw).hexdigest(), "model": model,
                    "replay_run_id": "demo", "run_id": "approved",
                    "request_selection_sha256": sha256(encode({"request": frozen, "selection": selected})).hexdigest()}
        approval_key = f"models/{model}/training-cutoffs/legacy-replay-approvals/demo/{cutoff}.json"
        # A separately reviewed fixture; the worker must never create this object.
        self.objects.objects[("synthetic", approval_key)] = encode(approval)
        return context, selected, key, approval_key, legacy

    def approval_command(self, evidence, key, *extra):
        from ml.retraining.replay_approval import main
        with TemporaryDirectory() as folder, io.StringIO() as output:
            path = Path(folder) / "prepared.json"
            path.write_bytes(evidence if isinstance(evidence, bytes) else json.dumps(evidence).encode())
            with patch("sys.stdout", output):
                main(["--prepared", str(path), "--legacy-key", key, "--replay-run-id", "demo",
                      "--run-id", "approved", *extra])
            return json.loads(output.getvalue())

    def approval_fixture(self, model="rec_model"):
        context, selected, key, target, _ = self.authorized_legacy_replay(model)
        expected = self.objects.objects.pop(("synthetic", target))
        return {"request": context, "selection": selected}, key, target, expected

    def test_preview_and_explicit_publication_match_both_real_prepare_callbacks(self):
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model):
                evidence, key, target, expected = self.approval_fixture(model)
                before = dict(self.objects.objects)
                view = self.approval_command(evidence, key)
                self.assertEqual(view["status"], "preview")
                self.assertEqual(view["key"], target)
                self.assertEqual(self.objects.objects, before)
                args = ["--publish-reviewed-sha256", view["review_sha256"]]
                for _ in range(2):
                    self.assertEqual(self.approval_command(evidence, key, *args)["status"], "verified")
                    self.assertEqual(self.objects.objects, {**before, ("synthetic", target): expected})
                tasks, worker, _ = self.graph(model)
                worker.training_input.side_effect = lambda context: evidence["selection"]
                self.assertEqual(tasks["prepare"](evidence["request"]), evidence["selection"])
                worker.train.assert_not_called()
                worker.build_relations.assert_not_called()

    def test_one_changed_approval_field_blocks_prepare_for_each_model(self):
        for model in ("rec_model", "conversion_model"):
            evidence, key, target, _ = self.approval_fixture(model)
            preview = self.approval_command(evidence, key)
            self.approval_command(evidence, key, "--publish-reviewed-sha256", preview["review_sha256"])
            record = self.objects.objects["synthetic", target]
            self.objects.objects["synthetic", target] = record.replace(b'"approved"', b'"other"')
            before = dict(self.objects.objects)
            tasks, worker, _ = self.graph(model)
            worker.training_input.side_effect = lambda context: evidence["selection"]
            with self.assertRaisesRegex(ValueError, "differs from the exact training request"):
                tasks["prepare"](evidence["request"])
            self.assertEqual(before, self.objects.objects)
            worker.train.assert_not_called()
            worker.build_relations.assert_not_called()

    def test_changed_preview_never_authorizes_writes(self):
        evidence, key, _, _ = self.approval_fixture()
        preview = self.approval_command(evidence, key)
        args = ["--publish-reviewed-sha256", preview["review_sha256"]]
        with patch.object(self.objects, "put_object") as put:
            for section, field, value in (("request", "current_version", "changed"),
                                          ("selection", "last_training_event_utc", "2019-11-14T12:00:00Z")):
                changed = deepcopy(evidence)
                changed[section][field] = value
                with self.assertRaisesRegex(ValueError, "Preview changed"):
                    self.approval_command(changed, key, *args)
            self.objects.objects["synthetic", key] += b"\n"
            with self.assertRaisesRegex(ValueError, "Preview changed"):
                self.approval_command(evidence, key, *args)
            put.assert_not_called()

    def test_command_rejects_inconsistent_or_ambiguous_input_before_storage(self):
        evidence, key, _, _ = self.approval_fixture()
        self.client.reset_mock()
        with self.assertRaises(ValueError):
            self.approval_command(evidence, key + ".other")
        with self.assertRaises(ValueError):
            self.approval_command(b'{"request":{},"request":{},"selection":{}}', key)
        for section, field, value in (("request", "run_id", "different"),
                                      ("request", "replay_run_id", "../demo"),
                                      ("selection", "replay_run_id", "different"),
                                      ("selection", "sample_bps", 100)):
            changed = deepcopy(evidence)
            changed[section][field] = value
            with self.assertRaises(ValueError):
                self.approval_command(changed, key)
        self.client.assert_not_called()

    def test_approval_publication_cannot_overwrite_a_conflict_or_hide_denial(self):
        from ml.trial_registry import ExistingObjectConflict
        evidence, key, target, _ = self.approval_fixture()
        review = self.approval_command(evidence, key)["review_sha256"]
        args = ["--publish-reviewed-sha256", review]
        denied = ClientError({"Error": {"Code": "AccessDenied"},
                              "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")
        with patch.object(self.objects, "put_object", side_effect=denied):
            with self.assertRaises(ClientError):
                self.approval_command(evidence, key, *args)
        self.assertNotIn(("synthetic", target), self.objects.objects)
        self.objects.objects["synthetic", target] = b"conflicting immutable evidence"
        before = dict(self.objects.objects)
        with self.assertRaises(ExistingObjectConflict):
            self.approval_command(evidence, key, *args)
        self.assertEqual(before, self.objects.objects)

    def test_original_change_during_publication_stops_and_does_not_repair(self):
        evidence, key, target, expected = self.approval_fixture()
        review = self.approval_command(evidence, key)["review_sha256"]
        original = self.objects.put_object

        def changed(**kwargs):
            original(**kwargs)
            self.objects.objects["synthetic", key] = b"external change"

        with patch.object(self.objects, "put_object", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "changed during publication"):
                self.approval_command(evidence, key, "--publish-reviewed-sha256", review)
        self.assertEqual(self.objects.objects["synthetic", key], b"external change")
        self.assertEqual(self.objects.objects["synthetic", target], expected)

    def test_approved_replay_preserves_legacy_and_legacy_retry_for_each_model(self):
        for model in ("rec_model", "conversion_model"):
            context, selected, key, _, legacy = self.authorized_legacy_replay(model)
            before = dict(self.objects.objects)
            claim_training_cutoff(context, selected)
            self.assertTrue(all(self.objects.objects[k] == v for k, v in before.items()))
            after = dict(self.objects.objects)
            claim_training_cutoff(context, selected)
            claim_training_cutoff(legacy, selection(legacy))
            with self.assertRaises(ValueError):
                claim_training_cutoff({**legacy, "run_id": "other"}, selection(legacy))
            self.assertEqual(self.objects.objects, after)
            self.assertEqual(json.loads(self.objects.objects[("synthetic", key)])["request"]["run_id"], "legacy")

    def test_approval_is_bound_to_every_request_and_selection_byte(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        before = dict(self.objects.objects)
        for field, value in (("run_id", "second"), ("code_version", "b" * 40),
                             ("current_version", "changed"), ("snapshot_id", "changed"),
                             ("previous_cutoff_utc", "2019-11-01T00:00:00Z")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                claim_training_cutoff({**context, field: value}, selected)
        with self.assertRaises(ValueError):
            claim_training_cutoff(context, {**selected, "sample_version": "changed"})
        self.assertEqual(self.objects.objects, before)

    def test_approval_requires_exact_schema_and_old_raw_hash(self):
        from ml.conversion_model.models.logistic.bundle_registry import encode
        context, selected, key, approval_key, _ = self.authorized_legacy_replay()
        raw = self.objects.objects[("synthetic", approval_key)]
        record = json.loads(raw)
        for field, value in (("format", "other"), ("legacy_sha256", "0" * 64),
                             ("legacy_key", "other"), ("model", "conversion_model"),
                             ("replay_run_id", "other"), ("run_id", "other"),
                             ("request_selection_sha256", "0" * 64), ("extra", True)):
            self.objects.objects[("synthetic", approval_key)] = encode({**record, field: value})
            before = dict(self.objects.objects)
            with self.subTest(field=field), self.assertRaises(ValueError):
                claim_training_cutoff(context, selected)
            self.assertEqual(self.objects.objects, before)
        self.objects.objects[("synthetic", approval_key)] = raw
        self.objects.objects[("synthetic", key)] += b" "
        with self.assertRaises(ValueError):
            claim_training_cutoff(context, selected)

    def test_request_cannot_supply_its_own_approval(self):
        context, selected, _, approval_key, _ = self.authorized_legacy_replay()
        approval = json.loads(self.objects.objects.pop(("synthetic", approval_key)))
        before = dict(self.objects.objects)
        with self.assertRaisesRegex(ValueError, "Missing explicit"):
            claim_training_cutoff({**context, "legacy_replay_approval": approval}, selected)
        self.assertEqual(self.objects.objects, before)

    def test_approval_does_not_allow_relabelled_original_run(self):
        context, selected, _, _, legacy = self.authorized_legacy_replay()
        before = dict(self.objects.objects)
        with self.assertRaisesRegex(ValueError, "relabelled"):
            claim_training_cutoff({**context, "run_id": legacy["run_id"]}, selected)
        self.assertEqual(self.objects.objects, before)

    def test_approval_read_access_error_is_not_treated_as_absent_or_allowed(self):
        context, selected, _, approval_key, _ = self.authorized_legacy_replay()
        original = self.objects.get_object
        for code, status in (("AccessDenied", 403), ("InternalError", 500), ("NoSuchBucket", 404)):
            def read(**kw):
                if kw["Key"] == approval_key:
                    raise ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "GetObject")
                return original(**kw)
            before = dict(self.objects.objects)
            with self.subTest(code=code), patch.object(self.objects, "get_object", side_effect=read):
                with self.assertRaises(ClientError):
                    claim_training_cutoff(context, selected)
            self.assertEqual(self.objects.objects, before)

    def test_legacy_read_failure_cannot_trigger_fallback_write(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        before = dict(self.objects.objects)
        with patch.object(self.objects, "get_object", side_effect=ConnectionError("read lost")):
            with self.assertRaises(ConnectionError):
                claim_training_cutoff(context, selected)
        self.assertEqual(self.objects.objects, before)

    def test_first_read_value_error_stops_even_with_valid_approval(self):
        original = self.objects.get_object
        for model in ("conversion_model", "rec_model"):
            with self.subTest(model=model):
                context, selected, key, _, _ = self.authorized_legacy_replay(model)
                before = dict(self.objects.objects)
                reads = []

                def read(**kwargs):
                    response = original(**kwargs)
                    if not reads:
                        response["Body"].close()
                    reads.append(kwargs["Key"])
                    return response

                with patch.object(self.objects, "get_object", side_effect=read):
                    with self.assertRaises(ValueError):
                        claim_training_cutoff(context, selected)
                self.assertEqual(reads, [key])
                self.assertEqual(self.objects.objects, before)

    def test_write_value_error_does_not_read_approval(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        before = dict(self.objects.objects)
        with patch.object(self.objects, "put_object", side_effect=ValueError("invalid write")), \
                patch.object(self.objects, "get_object", wraps=self.objects.get_object) as read:
            with self.assertRaisesRegex(ValueError, "invalid write"):
                claim_training_cutoff(context, selected)
            read.assert_not_called()
        self.assertEqual(self.objects.objects, before)

    def test_successful_write_with_wrong_readback_is_not_a_conflict(self):
        context, selected, key, _, _ = self.authorized_legacy_replay()
        before = dict(self.objects.objects)
        with patch.object(self.objects, "put_object", return_value={}), \
                patch.object(self.objects, "get_object", wraps=self.objects.get_object) as read:
            with self.assertRaises(ValueError):
                claim_training_cutoff(context, selected)
            read.assert_called_once_with(Bucket="synthetic", Key=key)
        self.assertEqual(self.objects.objects, before)

    def test_approved_replay_write_response_loss_retries_without_second_claim(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        original = self.objects.put_object
        def write(**kw):
            original(**kw)
            if "/replays/" in kw["Key"]:
                raise ConnectionError("lost response")
        with patch.object(self.objects, "put_object", side_effect=write):
            with self.assertRaises(ConnectionError):
                claim_training_cutoff(context, selected)
        before = dict(self.objects.objects)
        claim_training_cutoff(context, selected)
        self.assertEqual(self.objects.objects, before)

    def test_approved_replay_competing_runs_keep_only_approved_owner(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        def claim(index):
            changed = context if index == 0 else {**context, "run_id": f"other-{index}"}
            try:
                claim_training_cutoff(changed, selected)
                return index
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            winners = [x for x in pool.map(claim, range(16)) if x is not None]
        self.assertEqual(winners, [0])
        self.assertEqual(len([k for _, k in self.objects.objects if "/replays/" in k]), 1)

    def test_approved_replay_cannot_replace_existing_scoped_owner(self):
        context, selected, key, _, _ = self.authorized_legacy_replay()
        scoped = key.replace("/training-cutoffs/", "/training-cutoffs/replays/demo/")
        self.objects.objects[("synthetic", scoped)] = b'{"owner":"another"}'
        before = dict(self.objects.objects)
        with self.assertRaises(ValueError):
            claim_training_cutoff(context, selected)
        self.assertEqual(self.objects.objects, before)

    def test_legacy_mutation_after_approval_is_reported_without_restoration(self):
        context, selected, key, _, _ = self.authorized_legacy_replay()
        original = self.objects.put_object
        changed = b'{"external":"change"}'
        def write(**kw):
            original(**kw)
            if "/replays/" in kw["Key"]:
                self.objects.objects[("synthetic", key)] = changed
        with patch.object(self.objects, "put_object", side_effect=write):
            with self.assertRaisesRegex(ValueError, "Legacy training claim changed"):
                claim_training_cutoff(context, selected)
        self.assertEqual(self.objects.objects[("synthetic", key)], changed)

    def test_equivalent_cutoff_spelling_reuses_approved_claim(self):
        context, selected, _, _, _ = self.authorized_legacy_replay()
        claim_training_cutoff(context, selected)
        before = dict(self.objects.objects)
        claim_training_cutoff({**context, "cutoff_utc": utc(context["cutoff_utc"]).isoformat()}, selected)
        self.assertEqual(self.objects.objects, before)

    def test_approved_claim_through_prepare_still_never_starts_training(self):
        for model in ("conversion_model", "rec_model"):
            context, selected, _, approval_key, _ = self.authorized_legacy_replay(model)
            functions, worker, _ = self.graph(model)
            worker.training_input.return_value = selected
            worker.training_input.side_effect = None
            self.assertEqual(functions["prepare"](context), selected)
            worker.train.assert_not_called()
            worker.build_relations.assert_not_called()
            self.objects.objects.pop(("synthetic", approval_key))
            before = dict(self.objects.objects)
            with self.assertRaisesRegex(ValueError, "Missing explicit"):
                functions["prepare"](context)
            worker.train.assert_not_called()
            worker.build_relations.assert_not_called()
            self.assertEqual(self.objects.objects, before)

    def test_scoped_claim_cannot_be_bypassed_by_omitting_replay_identity(self):
        self.replay_claim("demo", "first")
        before = dict(self.objects.objects)
        with self.assertRaises(ValueError):
            self.prepare("rec_model", "legacy")
        self.assertEqual(self.objects.objects, before)

    def test_same_replay_concurrent_runs_keep_one_owner(self):
        def claim(n):
            try:
                self.replay_claim("demo", f"run-{n}")
                return n
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            winners = [v for v in pool.map(claim, range(16)) if v is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(self.objects.objects), 2)

    def test_scoped_claim_lost_response_is_retryable(self):
        original = self.objects.put_object
        def lose_response(**kwargs):
            original(**kwargs)
            if "/replays/" in kwargs["Key"]:
                raise ConnectionError("lost response")
        with patch.object(self.objects, "put_object", side_effect=lose_response):
            with self.assertRaises(ConnectionError):
                self.replay_claim("demo", "first")
        self.replay_claim("demo", "first")
        with self.assertRaises(ValueError):
            self.replay_claim("demo", "another")

    def test_restart_does_not_silently_clear_previous_cutoff(self):
        spec = {**request("rec_model"), "replay_run_id": "demo",
                "previous_cutoff_utc": "2019-11-15T00:00:00Z"}
        with self.assertRaisesRegex(ValueError, "Duplicate or older"):
            run_inputs(spec, quality(), load_targets())
        context = run_inputs({**spec, "previous_cutoff_utc": None}, quality(), load_targets())
        self.assertIsNone(context["previous_cutoff_utc"])

    def test_guard_write_lost_response_does_not_allow_legacy_fallback(self):
        original = self.objects.put_object
        def lose_response(**kwargs):
            original(**kwargs)
            raise ConnectionError("lost guard response")
        with patch.object(self.objects, "put_object", side_effect=lose_response):
            with self.assertRaises(ConnectionError):
                self.replay_claim("demo", "first")
        with self.assertRaises(ValueError):
            self.prepare("rec_model", "fallback")
        self.replay_claim("demo", "first")

    def test_gate_and_prepare_pass_verified_replay_without_training(self):
        for model in ("rec_model", "conversion_model"):
            functions, worker, sdk = self.graph(model)
            worker.training_input.side_effect = lambda c: {**selection(c), "replay_run_id": c["replay_run_id"]}
            for replay, run in (("rehearsal", "one"), ("demo", "two")):
                spec = {**request(model), "run_id": run, "replay_run_id": replay,
                        "previous_cutoff_utc": None,
                        "evaluation_period_utc": ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]}
                with patch.dict(sys.modules, {"airflow.sdk": sdk}):
                    context = functions["gate"](spec, {**quality(), "run_id": run}, load_targets())
                selected = functions["prepare"](context)
                self.assertEqual(selected["replay_run_id"], replay)
            worker.train.assert_not_called()
            worker.build_relations.assert_not_called()

    def frozen_provider(self, replay):
        from ml.retraining.tests.test_recommendation_inputs import FrozenInputTests

        fixture = FrozenInputTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.spec["selection"]["replay_run_id"] = replay
        return fixture, fixture.refresh()

    def test_file_adapter_keeps_replay_identity_through_gate_prepare_and_retry(self):
        fixture, provider = self.frozen_provider("rehearsal")
        functions, worker, sdk = self.graph("rec_model")
        worker.training_input.side_effect = provider.training_input
        spec = {**fixture.context, "replay_run_id": "rehearsal", "previous_cutoff_utc": None}
        with patch.dict(sys.modules, {"airflow.sdk": sdk}):
            context = functions["gate"](spec, quality(), load_targets())
        selected = functions["prepare"](context)
        self.assertEqual(selected["replay_run_id"], "rehearsal")
        self.assertEqual(selected["input_manifest_sha256"], provider.checksum)
        before = dict(self.objects.objects)
        self.assertEqual(functions["prepare"](context), selected)
        self.assertEqual(self.objects.objects, before)
        scoped = [json.loads(value) for (_, key), value in before.items() if "/replays/" in key]
        self.assertEqual(len(scoped), 1)
        self.assertEqual(scoped[0]["selection"], selected)
        self.assertEqual(scoped[0]["request"]["replay_run_id"], "rehearsal")
        worker.train.assert_not_called()
        worker.build_relations.assert_not_called()

    def test_file_adapter_wrong_or_missing_replay_stops_before_claim(self):
        fixture, provider = self.frozen_provider("rehearsal")
        functions, worker, sdk = self.graph("rec_model")
        worker.training_input.side_effect = provider.training_input
        for supplied in ({}, {"replay_run_id": "demo"}, {"replay_run_id": None}):
            with self.subTest(request=supplied):
                spec = {**fixture.context, **supplied}
                with patch.dict(sys.modules, {"airflow.sdk": sdk}):
                    context = functions["gate"](spec, quality(), load_targets())
                with self.assertRaisesRegex(ValueError, "replay_run_id"):
                    functions["prepare"](context)
        self.client.assert_not_called()
        self.assertEqual(self.objects.objects, {})
        worker.train.assert_not_called()
        worker.build_relations.assert_not_called()


if __name__ == "__main__":
    unittest.main()
