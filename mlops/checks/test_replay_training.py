"""Pre-trigger contract tests. ML owns file checks and the frozen evidence."""

from copy import deepcopy
from hashlib import sha256
import json
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import request
from mlops.replay_training import validate_request
from mlops.checks.test_replay_automation import ReplayCase
from mlops.replay_clock import ReplaySchedule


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


class ReplayInventoryTests(ReplayCase):
    """Use the ML export fixture and real incoming writer, without contacting live services."""

    def setUp(self):
        super().setUp()
        from ml.retraining.tests.test_replay_materials import MaterialsTests
        from ml.retraining import scheduled_replay as gate

        self.export = MaterialsTests()
        self.addCleanup(self.export.doCleanups)
        self.export.setUp()
        self.run = self.export.settings["replay_run_id"]
        self.schedule = ReplaySchedule.from_env(dict(self.env, REPLAY_RUN_ID=self.run,
                                                      REPLAY_FIRST_CUTOFF_UTC=self.export.cutoff))
        self.move("2019-12-01T00:00:00Z")
        self.key = f"rec:replay:training:{self.run}"
        self.manifest = self.export.root / "materials.json"
        self.digest = self.export.root / "approved.sha256"
        os.environ.pop("ML_REPLAY_MATERIALS_SHA256", None)
        os.environ.update(ML_REPLAY_MATERIALS_PATH=str(self.manifest),
                          ML_REPLAY_MATERIALS_SHA256_PATH=str(self.digest))
        live = self.export.live
        live["conversion_model"].update(calibration=None, model_sha256=self.export.files["baselines/current/logistic.json"])
        live["rec_model"].update(ranker_sha256=self.export.files["baselines/recommendation/ranker.txt"])
        self.enterContext(patch.object(gate, "_closed", return_value=True))
        self.reader = self.enterContext(patch.object(gate, "read_live", side_effect=lambda _, model: live[model]))
        self.enterContext(patch.object(gate, "_validated_pair", side_effect=self.pair))
        service = self.enterContext(patch("ml.retraining.service_validation.ServiceValidation"))
        service.return_value.runtime.side_effect = lambda context: live[context["model"]]
        self.prepare = self.enterContext(patch("mlops.replay_training.prepare_due"))
        self.prepare.side_effect = lambda run, cutoff, s3: dict(run_id="run-" + cutoff[11:13],
                                                               input_manifests={}, input_check={})

    def pair(self, run, cutoff, plan, s3, bucket):
        folder = self.export.root / plan["run_id"] / "incoming"
        return folder, dict(run_id=plan["run_id"], cutoff_utc=cutoff), plan

    def publish(self):
        body = dict(export_root=str(self.export.path), verified_hashes=self.export.files,
                    settings=self.export.settings)
        raw = json.dumps(body).encode()
        self.manifest.write_bytes(raw)
        self.digest.write_text(sha256(raw).hexdigest() + "\n", encoding="ascii")

    def poll(self):
        from mlops.replay_training import next_training

        return next_training(self.client, self.schedule, self.ti, Mock())

    def test_missing_inventory_waits_without_reservation_then_retries_same_cutoff(self):
        self.assertIsNone(self.poll())
        self.manifest.write_bytes(b"{}")
        self.assertIsNone(self.poll())
        self.reader.assert_not_called()
        self.prepare.assert_not_called()
        self.assertFalse(self.client.exists(self.key))
        self.publish()
        self.assertEqual(self.poll()["run_id"], "run-00")

    def complete_first(self):
        self.publish()
        self.assertEqual(self.poll()["run_id"], "run-00")
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: int("run-00" in run_ids)
        self.ti.get_dagrun_state.return_value = "success"

    def test_new_baseline_in_combined_inventory_supplies_06_without_env_change(self):
        self.complete_first()
        self.export.add("baselines/new/ranker.txt", "new ranker")
        self.export.live["rec_model"].update(version="v3", bundle_sha256="c"*64,
                                            ranker_sha256=self.export.files["baselines/new/ranker.txt"])
        self.assertIsNone(self.poll())
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T06:00:00Z"))
        self.assertFalse((self.export.root / "run-06" / "incoming").exists())
        self.prepare.assert_called_once()
        entry = self.export.settings["cutoffs"]["2019-11-27T06:00:00Z"]["baselines"]["rec_model"]
        entry["c"*64] = dict(entry["b"*64], version="v3", folder="baselines/new")
        self.publish()
        self.assertEqual(self.poll()["run_id"], "run-06")
        incoming = self.export.root / "run-06" / "incoming"
        sources = json.loads((incoming / "sources.json").read_bytes())
        self.assertEqual(sources["rec_model"]["current_version"], "v3")
        self.assertEqual(sources["previous_cutoff_utc"], self.export.cutoff)
        self.assertEqual(json.loads((incoming / "common-request.json").read_bytes())["run_id"], "run-06")

    def test_conversion_change_waits_at_12_until_matching_inventory(self):
        self.complete_first()
        self.assertEqual(self.poll()["run_id"], "run-06")
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: len({"run-00", "run-06"}.intersection(run_ids))
        self.export.live["conversion_model"].update(version="v4", bundle_sha256="d"*64)
        self.assertIsNone(self.poll())
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T12:00:00Z"))
        entry = self.export.settings["cutoffs"]["2019-11-27T12:00:00Z"]["baselines"]["conversion_model"]
        entry["d"*64] = dict(entry["a"*64], version="v4")
        self.publish()
        self.assertEqual(self.poll()["run_id"], "run-12")

    def test_bad_checksum_is_not_a_model_update(self):
        self.complete_first()
        self.export.live["rec_model"].update(version="v3", bundle_sha256="c"*64)
        self.digest.write_bytes(b"0"*64)
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.poll()
        self.publish()
        self.export.live["rec_model"].update(version="v2")
        with self.assertRaises(ValueError):
            self.poll()
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T06:00:00Z"))

    def test_wrong_version_known_digest_and_pinned_inventory_still_fail(self):
        self.complete_first()
        self.export.live["rec_model"].update(version="v3")
        with self.assertRaises(ValueError):
            self.poll()
        self.export.live["rec_model"].update(bundle_sha256="c"*64)
        os.environ.pop("ML_REPLAY_MATERIALS_SHA256_PATH")
        os.environ["ML_REPLAY_MATERIALS_SHA256"] = self.digest.read_text().strip()
        with self.assertRaises(ValueError):
            self.poll()
        self.prepare.assert_called_once()

    def test_changed_inventory_or_raw_file_rejected_before_reservation(self):
        self.publish()
        self.manifest.write_bytes(self.manifest.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.poll()
        self.publish()
        (self.export.path / "00/purchase/snapshot/snapshot.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "changed worker input"):
            self.poll()
        self.prepare.assert_not_called()
        self.assertFalse(self.client.exists(self.key))
