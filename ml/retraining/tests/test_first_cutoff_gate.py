"""Synthetic replay and in-memory grants only. No external writes or actual training."""
from datetime import timedelta
from hashlib import sha256
import json
import os
import unittest
from unittest.mock import Mock, patch

from ml.conversion_model.models.logistic.bundle_registry import encode
from ml.retraining.cutoff_inputs import MODELS
from ml.retraining.tests import test_cutoff_inputs, test_replay_catalog
from ml.retraining.steps import utc


class FirstCutoffTests(unittest.TestCase):
    def setUp(self):
        from mlops.replay_clock import ReplaySchedule
        from ml.retraining.scheduled_inputs import _publish

        self.case = test_cutoff_inputs.CutoffInputsTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.dict(os.environ, MODEL_BUCKET="fixture", MODEL_PREFIX="trial"))
        self.case.source["mode"] = "demo"
        self.common, sources, self.store = self.case.request(raw=True)
        self.folder = self.case.output / self.common["run_id"]
        _publish(self.folder / "incoming", self.common, sources)
        cutoff = utc(self.common["cutoff_utc"])
        self.schedule = ReplaySchedule(self.common["replay_run_id"], cutoff, timedelta(hours=6))
        self.keys = {m: f"trial/{m}/training-cutoffs/{cutoff.isoformat()}.json" for m in MODELS}
        self.expected = {"run_id": self.common["run_id"], "sha256": {}}
        for model in MODELS:
            raw = encode({"request": {"model": model, "cutoff_utc": cutoff.isoformat(),
                                      "run_id": "old"}, "selection": {}})
            self.store.objects["fixture", self.keys[model]] = raw
            self.expected["sha256"][model] = sha256(raw).hexdigest()

        self.expected["replay_run_id"] = self.schedule.run
        self.expected["cutoff_utc"] = self.common["cutoff_utc"]

    def plan(self):
        from ml.retraining.replay_review import preapproval_plan
        return preapproval_plan(self.expected, self.store)

    def approve(self):
        from ml.retraining.replay_review import publish_preapproval
        plan = self.plan()
        publish_preapproval(self.expected, self.store, plan["review_sha256"])
        return plan

    def ready(self):
        from ml.retraining.replay_review import first_cutoff_ready
        try:
            return first_cutoff_ready(self.common, self.store, self.schedule, self.expected)
        finally:
            self.case.train.assert_not_called()

    def test_preview_only_needs_old_records(self):
        before = dict(self.store.objects)
        self.assertEqual(self.plan()["approval"]["run_id"], self.common["run_id"])
        self.assertEqual(before, self.store.objects)
        self.assertFalse((self.folder / "inputs").exists())

    def test_wrong_review_cannot_publish(self):
        from ml.retraining.replay_review import publish_preapproval
        before = dict(self.store.objects)
        with self.assertRaises(ValueError):
            publish_preapproval(self.expected, self.store, "0" * 64)
        self.assertEqual(before, self.store.objects)

    def test_pins_alone_never_authorize_selection(self):
        before = dict(self.store.objects)
        with self.assertRaisesRegex(ValueError, "preapproval"):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_exact_pair_automatically_binds_worker_receipts_and_retries(self):
        from ml.retraining.airflow_tasks import claim_training_cutoff
        from ml.retraining.replay_review import review_first_cutoff
        import sys

        original = dict(self.store.objects)
        grant = self.approve()
        self.assertTrue(self.ready())
        after = dict(self.store.objects)
        self.assertTrue(self.ready())
        self.assertEqual(after, self.store.objects)
        self.assertEqual(len(after) - len(original), 3)
        self.assertEqual(after["fixture", grant["key"]], encode(grant["approval"]))
        spec = json.loads((self.folder / "inputs/request.json").read_bytes())
        review = review_first_cutoff(spec, self.store, self.schedule)
        self.assertTrue(review["ready"])
        for part in review["models"].values():
            prepared = part["prepared"]
            with patch.dict(sys.modules, boto3=Mock(client=Mock(return_value=self.store))):
                claim_training_cutoff(prepared["request"], prepared["selection"])
        for key, raw in original.items():
            self.assertEqual(self.store.objects[key], raw)

    def test_mismatched_preapproval_stops_both(self):
        grant = self.approve()
        self.store.objects["fixture", grant["key"]] = b"{}"
        before = dict(self.store.objects)
        with self.assertRaisesRegex(ValueError, "preapproval"):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_approval_for_another_training_id_cannot_be_reused(self):
        self.approve()
        self.common["run_id"] = self.expected["run_id"] = "new-other"
        with self.assertRaisesRegex(ValueError, "preapproval"):
            self.ready()

    def test_approval_for_another_replay_cannot_be_reused(self):
        self.approve()
        self.expected["replay_run_id"] = "different"
        with self.assertRaises(ValueError):
            self.ready()

    def test_changed_original_stops_before_either_receipt(self):
        self.approve()
        self.store.objects["fixture", self.keys["rec_model"]] += b" "
        before = dict(self.store.objects)
        with self.assertRaisesRegex(ValueError, "claim"):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_missing_claim_cannot_become_a_new_run(self):
        del self.store.objects["fixture", self.keys["conversion_model"]]
        with self.assertRaisesRegex(ValueError, "claim"):
            self.plan()

    def test_changed_check_cannot_release_retry(self):
        self.approve()
        self.assertTrue(self.ready())
        (self.folder / "inputs/check.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.ready()

    def test_changed_sources_cannot_reuse_a_cached_request(self):
        self.approve()
        self.assertTrue(self.ready())
        before = dict(self.store.objects)
        (self.folder / "incoming/sources.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_worker_selection_mismatch_leaves_no_new_receipt(self):
        from ml.retraining import replay_review
        self.approve()
        before = dict(self.store.objects)
        prepare = replay_review._prepare

        def changed(request, model, *args):
            result = prepare(request, model, *args)
            if model == "rec_model":
                result["selection"]["sample_user_list_sha256"] = "f" * 64
            return result

        with patch.object(replay_review, "_prepare", side_effect=changed), self.assertRaises(ValueError):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_conflicting_second_receipt_leaves_first_unwritten(self):
        self.approve()
        base, name = self.keys["rec_model"].rsplit("/", 1)
        self.store.objects["fixture", f"{base}/legacy-replay-approvals/{self.schedule.run}/{name}"] = b"{}"
        before = dict(self.store.objects)
        with self.assertRaisesRegex(ValueError, "approval"):
            self.ready()
        self.assertEqual(before, self.store.objects)

    def test_partial_write_retries_only_identical_bytes(self):
        self.approve()
        real = self.store.put_object

        def interrupted(**kw):
            if "/rec_model/" in kw["Key"]:
                raise OSError("storage unavailable")
            return real(**kw)

        with patch.object(self.store, "put_object", side_effect=interrupted), self.assertRaises(OSError):
            self.ready()
        partial = dict(self.store.objects)
        self.assertTrue(self.ready())
        self.assertEqual(len(self.store.objects), len(partial) + 1)
        for key, value in partial.items():
            self.assertEqual(self.store.objects[key], value)

    def test_permission_failure_is_not_an_approval_wait(self):
        from botocore.exceptions import ClientError
        error = ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        with patch.object(self.store, "get_object", side_effect=error), self.assertRaises(ClientError):
            self.ready()

    def test_bad_cutoff_rejected(self):
        self.expected["cutoff_utc"] = "2019-10-27T06:00:00Z"
        with self.assertRaises(ValueError):
            self.ready()

    def test_already_claimed_replay_never_released(self):
        key = self.keys["rec_model"]
        base, name = key.rsplit("/", 1)
        self.store.objects["fixture", f"{base}/replays/{self.schedule.run}/{name}"] = b"{}"
        with self.assertRaisesRegex(ValueError, "claim"):
            self.ready()


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_replay_catalog.CatalogTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        from ml.retraining.replay_handoff import handoff_paths
        self.enterContext(patch.dict(os.environ, handoff_paths(self.fixture.root, "new")))
        self.pins = {"run_id": "run-00", "replay_run_id": "new", "cutoff_utc": test_replay_catalog.TIMES[0],
                     "sha256": {m: sha256(m.encode()).hexdigest() for m in MODELS}}
        self.fixture.policy["first_cutoff_claims"] = self.pins

    def test_pinned_legacy_hashes_only_reach_first_cutoff(self):
        first = self.fixture.fixed_run(0)
        self.assertEqual(first["first_cutoff_claims"], self.pins)
        self.assertEqual(first, self.fixture.fixed_reader(test_replay_catalog.TIMES[0]))
        self.assertNotIn("first_cutoff_claims", self.fixture.refresh(1))

    def test_existing_scheduler_does_not_reserve_until_both_are_approved(self):
        from ml.retraining import scheduled_replay as gate
        from mlops import replay_training as scheduler

        f = self.fixture
        f.fixed_run(0)
        cutoff = test_replay_catalog.TIMES[0]
        schedule = Mock(run="new", first=utc(cutoff), interval=timedelta(hours=6))
        schedule.clock.return_value = dict(replay_run_id="new", status="replaying",
                                           replay_time_utc="2019-12-01T00:00:00Z")
        client, ti = Mock(), Mock()
        client.hgetall.return_value = {}
        ti.get_dr_count.return_value = 0
        self.enterContext(patch.dict(os.environ, ML_REPLAY_CATALOG_ROOT=str(f.root),
                                     ML_REQUIRE_CUTOFF_MANIFESTS="1", MODEL_BUCKET="fixture"))
        self.enterContext(patch.object(gate, "_closed", return_value=True))
        self.enterContext(patch.object(gate, "read_live", side_effect=lambda s, m: f.live[m]))
        service = self.enterContext(patch("ml.retraining.service_validation.ServiceValidation"))
        service.return_value.runtime.side_effect = lambda ctx: f.live[ctx["model"]]
        request = dict(run_id="run-00")
        folder = f.f.root / "run-00" / "incoming"
        pair = self.enterContext(patch.object(gate, "_validated_pair",
                                              side_effect=lambda r, c, p, s, b: (folder, request, p)))
        spec = dict(request, input_manifests={}, input_check={})
        prepare = self.enterContext(patch.object(scheduler, "prepare_due", return_value=spec))
        review = self.enterContext(patch("ml.retraining.replay_review.first_cutoff_ready", side_effect=[ValueError("missing preapproval"), True]))
        args = client, schedule, ti, None
        ticket = ["new", cutoff]
        with self.assertRaisesRegex(ValueError, "preapproval"):
            scheduler.next_training(*args, ticket=ticket)
        review.assert_called_once_with(request, None, schedule, self.pins)
        self.assertNotIn("first_cutoff_claims", pair.call_args.args[2])
        client.hsetnx.assert_not_called()
        prepare.assert_not_called()
        self.assertEqual(scheduler.next_training(*args, ticket=ticket), spec)
        client.hsetnx.assert_called_once()

    def test_split_first_cutoff_requires_pins_but_later_cutoffs_do_not(self):
        from ml.retraining.scheduled_replay import _first_claims

        first, second = test_replay_catalog.TIMES[:2]
        plan = dict(previous_cutoff_utc=None, conversion_model={"replay_sources": {}})
        with self.assertRaisesRegex(ValueError, "preapproval policy"):
            _first_claims(plan, "new", first)
        plan["previous_cutoff_utc"] = first
        self.assertIsNone(_first_claims(plan, "new", second))
        plan["first_cutoff_claims"] = self.pins
        with self.assertRaises(ValueError):
            _first_claims(plan, "new", second)

    def test_missing_one_digest_is_not_an_opt_out(self):
        del self.pins["sha256"]["rec_model"]
        with self.assertRaises(ValueError):
            self.fixture.refresh(0)
