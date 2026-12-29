"""Pre-trigger contract tests. ML owns file checks and the frozen evidence."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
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
        self.digest.write_bytes(sha256(raw).hexdigest().encode("ascii") + b"\n")

    def poll(self):
        from mlops.replay_training import next_training

        return next_training(self.client, self.schedule, self.ti, Mock())

    def use_hourly_inventory(self, anchor="00"):
        self.folder = self.export.path / "_ml" / self.run
        os.environ.update(ML_REPLAY_MATERIALS_PATH=str(self.folder / anchor / "materials.json"),
                          ML_REPLAY_MATERIALS_SHA256_PATH=str(self.folder / anchor / "materials.json.sha256"))

    def publish_hour(self, hour):
        folder = self.folder / hour
        folder.mkdir(parents=True, exist_ok=True)
        self.manifest = folder / "materials.json"
        self.digest = folder / "materials.json.sha256"
        cutoff = f"2019-11-27T{hour}:00:00Z"
        only_current = {cutoff: self.export.settings["cutoffs"][cutoff]}
        with patch.dict(self.export.settings, cutoffs=only_current):
            self.publish()

    def test_hourly_inventory_uses_only_the_due_cutoff_without_changing_env(self):
        self.use_hourly_inventory()
        completed = set()
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: len(completed.intersection(run_ids))
        self.ti.get_dagrun_state.return_value = "success"
        for hour in ("12", "00", "06"):
            self.publish_hour(hour)
        for hour in ("00", "06", "12"):
            spec = self.poll()
            self.assertEqual(spec["run_id"], "run-" + hour)
            completed.add(spec["run_id"])
        self.assertIsNone(self.poll())
        self.assertEqual(self.prepare.call_count, 3)

    def test_hourly_inventory_follows_model_replaced_after_00(self):
        self.use_hourly_inventory()
        self.publish_hour("00")
        first_manifest = self.manifest
        original = first_manifest.read_bytes()
        self.publish_hour("06")
        completed = set()
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: len(completed.intersection(run_ids))
        self.ti.get_dagrun_state.return_value = "success"
        self.assertEqual(self.poll()["run_id"], "run-00")
        completed.add("run-00")
        self.export.add("baselines/new/ranker.txt", "new ranker")
        self.export.live["rec_model"].update(version="v3", bundle_sha256="c"*64,
                                            ranker_sha256=self.export.files["baselines/new/ranker.txt"])
        self.assertIsNone(self.poll())
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T06:00:00Z"))
        self.prepare.assert_called_once()
        for hour in ("06", "12"):
            cutoff = f"2019-11-27T{hour}:00:00Z"
            entry = self.export.settings["cutoffs"][cutoff]["baselines"]["rec_model"]
            entry["c"*64] = dict(entry["b"*64], version="v3", folder="baselines/new")
            self.publish_hour(hour)
            run_id = "run-" + hour
            self.assertEqual(self.poll()["run_id"], run_id)
            sources = self.export.root / run_id / "incoming" / "sources.json"
            self.assertEqual(json.loads(sources.read_bytes())["rec_model"]["current_version"], "v3")
            completed.add(run_id)
        self.assertEqual(first_manifest.read_bytes(), original)
        self.assertIsNone(self.poll())

    def test_missing_hour_or_sidecar_waits_without_falling_back(self):
        self.use_hourly_inventory("HH")
        self.publish_hour("00")
        self.publish_hour("12")
        self.assertEqual(self.poll()["run_id"], "run-00")
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: int("run-00" in run_ids)
        self.ti.get_dagrun_state.return_value = "success"
        self.assertIsNone(self.poll())
        self.publish_hour("06")
        self.digest.rename(self.digest.with_suffix(".pending"))
        self.assertIsNone(self.poll())
        self.prepare.assert_called_once()
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T06:00:00Z"))
        self.digest.with_suffix(".pending").rename(self.digest)
        self.assertEqual(self.poll()["run_id"], "run-06")

    def test_hourly_checksum_mismatch_blocks_new_input_but_not_reserved_resend(self):
        self.use_hourly_inventory()
        self.publish_hour("00")
        first = self.poll()
        reservation = self.client.hget(self.key, self.export.cutoff)
        self.digest.write_bytes(b"0"*64 + b"\n")
        self.assertEqual(self.poll(), first)
        self.assertEqual(self.client.hget(self.key, self.export.cutoff), reservation)
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: int("run-00" in run_ids)
        self.ti.get_dagrun_state.return_value = "success"
        self.publish_hour("06")
        self.digest.write_bytes(b"0"*64 + b"\n")
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.poll()
        self.assertFalse(self.client.hexists(self.key, "2019-11-27T06:00:00Z"))
        self.assertFalse((self.export.root / "run-06" / "incoming").exists())

    def test_hourly_inventory_rejects_wrong_run_or_cross_hour_marker(self):
        self.use_hourly_inventory()
        self.publish_hour("00")
        with patch.dict(os.environ, ML_REPLAY_MATERIALS_SHA256_PATH=str(self.folder / "06" / self.digest.name)):
            with self.assertRaises(ValueError):
                self.poll()
        other = self.folder.parent / "other" / "00"
        with patch.dict(os.environ, ML_REPLAY_MATERIALS_PATH=str(other / self.manifest.name),
                        ML_REPLAY_MATERIALS_SHA256_PATH=str(other / self.digest.name)):
            with self.assertRaises(ValueError):
                self.poll()
        self.prepare.assert_not_called()

    def test_hourly_inventory_rejects_export_root_substitution(self):
        self.use_hourly_inventory()
        self.publish_hour("00")
        data = json.loads(self.manifest.read_bytes())
        data["export_root"] = str(self.export.root)
        self.manifest.write_bytes(json.dumps(data).encode())
        self.digest.write_bytes(sha256(self.manifest.read_bytes()).hexdigest().encode() + b"\n")
        with self.assertRaisesRegex(ValueError, "export root"):
            self.poll()
        self.prepare.assert_not_called()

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


class CatalogTaskTests(ReplayCase):
    def setUp(self):
        super().setUp()
        from tempfile import TemporaryDirectory

        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cutoff = "2019-11-27T00:00:00Z"
        self.schedule = ReplaySchedule.from_env(dict(self.env, REPLAY_FIRST_CUTOFF_UTC=self.cutoff))
        self.move("2019-12-01T00:00:00Z")
        self.key = f"rec:replay:training:{self.run}"
        self.refs = self.root / "_refs" / self.run / "00.json"
        self.refs.parent.mkdir(parents=True)
        output = self.root / "_ml" / self.run / "00" / "materials.json"
        os.environ.update(ML_RETRAINING_OUTPUT_ROOT=str(self.root), ML_REPLAY_CATALOG_ROOT=str(self.root),
                          ML_REPLAY_MATERIALS_PATH=str(output), ML_REPLAY_MATERIALS_SHA256_PATH=str(output)+".sha256")
        os.environ.pop("ML_REPLAY_MATERIALS_SHA256", None)
        self.data = {"path": str(self.root / "data.json"), "sha256": "a"*64}
        self.policy = {"path": str(self.root / "policy.json"), "sha256": "b"*64}
        self.payload = dict(replay_run_id=self.run, cutoff_utc=self.cutoff, data_ref=self.data, policy_ref=self.policy)
        self.s3 = Mock()
        self.catalog = self.enterContext(patch("mlops.replay_training._catalog_writer"))

    def refresh(self):
        from mlops.replay_training import refresh_materials
        return refresh_materials(self.client, self.schedule, self.ti, self.s3)

    def source(self, name, run=None, cutoff=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(dict(replay_run_id=run or self.run, cutoffs={cutoff or self.cutoff: {}})).encode()
        path.write_bytes(raw)
        digest = sha256(raw).hexdigest()
        path.with_suffix(".json.sha256").write_bytes((digest + "\n").encode("ascii"))
        return dict(path=str(path), sha256=digest)

    def test_supplies_both_verified_refs_without_manual_handoff(self):
        policy = self.source("policy.json")
        self.assertIsNone(self.refresh())
        (self.root / "data.json").write_bytes(b"unfinished")
        self.assertIsNone(self.refresh())
        self.catalog.assert_not_called()
        data = self.source("data.json")
        self.assertEqual(self.refresh(), [self.run, self.cutoff])
        self.catalog.assert_called_once_with(self.root, data, policy, self.s3)
        self.assertFalse(self.refs.exists())
        self.assertFalse(self.client.exists(self.key))

    def test_waits_for_missing_cutoff_but_rejects_wrong_replay(self):
        self.source("policy.json")
        self.source("data.json", cutoff="2019-11-27T06:00:00Z")
        self.assertIsNone(self.refresh())
        self.source("data.json", run="other")
        with self.assertRaises(ValueError):
            self.refresh()
        self.catalog.assert_not_called()

    def test_automatic_refs_reject_tampered_inputs_and_invalid_markers(self):
        for name in ("data.json", "policy.json"):
            with self.subTest(name=name):
                self.source("policy.json")
                self.source("data.json")
                path = self.root / name
                path.write_bytes(path.read_bytes() + b" ")
                with self.assertRaises(ValueError):
                    self.refresh()
                self.source(name)
                path.with_suffix(".json.sha256").write_bytes(b"not-a-digest\n")
                with self.assertRaises(ValueError):
                    self.refresh()
        self.catalog.assert_not_called()
        self.assertFalse(self.client.exists(self.key))

    def test_ref_paths_cannot_escape_or_consume_the_generated_catalog(self):
        self.source("policy.json")
        for path in (self.root.parent / "other.json", self.root / "_ml" / "materials.json"):
            with patch.dict(os.environ, ML_REPLAY_DATA_PATH=str(path)), self.assertRaises(ValueError):
                self.refresh()
        self.catalog.assert_not_called()

    def test_does_not_choose_between_manual_and_automatic_sources(self):
        self.refs.write_text(json.dumps(self.payload))
        self.source("policy.json")
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.refresh()
        self.catalog.assert_not_called()

    def test_published_but_missing_data_or_incomplete_policy_blocks(self):
        self.source("policy.json")
        (self.root / "data.json.sha256").write_bytes(b"a"*64 + b"\n")
        with self.assertRaisesRegex(ValueError, "source is missing"):
            self.refresh()
        self.source("policy.json", cutoff="2019-11-27T06:00:00Z")
        with self.assertRaisesRegex(ValueError, "policy is missing"):
            self.refresh()
        self.catalog.assert_not_called()

    def test_changed_marker_defers_until_the_next_poll(self):
        from mlops.replay_training import _handoff_bytes

        self.source("policy.json")
        self.source("data.json")
        marker = self.root / "data.json.sha256"
        reads = iter((marker.read_bytes(), b"a"*64 + b"\n"))

        def rotating(path):
            return next(reads) if path == marker else _handoff_bytes(path)

        with patch("mlops.replay_training._handoff_bytes", side_effect=rotating):
            self.assertIsNone(self.refresh())
        self.catalog.assert_not_called()
        self.assertFalse(self.client.exists(self.key))
        self.assertEqual(self.refresh(), [self.run, self.cutoff])

    def test_waits_then_calls_writer_once_without_reserving(self):
        self.assertIsNone(self.refresh())
        self.refs.write_text(json.dumps(dict(self.payload, data_ref=None)))
        self.assertIsNone(self.refresh())
        self.catalog.assert_not_called()
        self.refs.write_text(json.dumps(self.payload))
        self.catalog.return_value.refresh.return_value = None
        self.assertIsNone(self.refresh())
        self.catalog.assert_called_once_with(self.root, self.data, self.policy, self.s3)
        self.catalog.return_value.refresh.assert_called_once_with(self.client, self.schedule, self.cutoff)
        self.assertFalse(self.client.exists(self.key))

    def test_invalid_sources_block_instead_of_waiting(self):
        for change in (dict(replay_run_id="other"), dict(cutoff_utc="2019-11-27T06:00:00Z"),
                       dict(data_ref=dict(self.data, sha256="bad")), dict(policy_ref=dict(self.policy, path="relative"))):
            self.refs.write_text(json.dumps(dict(self.payload, **change)))
            with self.assertRaises(ValueError):
                self.refresh()
        self.catalog.assert_not_called()
        self.refs.write_text(json.dumps(self.payload))
        self.catalog.return_value.refresh.side_effect = ValueError("checksum")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.refresh()
        self.assertFalse(self.client.exists(self.key))

    def test_resend_never_calls_catalog_or_requires_refs(self):
        original = json.dumps(dict(run_id="run-00", sha256="a"*64))
        self.client.hset(self.key, self.cutoff, original)
        self.assertEqual(self.refresh(), [self.run, self.cutoff])
        self.catalog.assert_not_called()
        self.assertEqual(self.client.hget(self.key, self.cutoff), original)

    def test_no_writer_when_training_active_or_after_last_cutoff(self):
        self.refs.write_text(json.dumps(self.payload))
        self.ti.get_dr_count.return_value = 1
        self.assertIsNone(self.refresh())
        self.ti.get_dr_count.return_value = 0
        for hour in ("00", "06", "12"):
            self.client.hset(self.key, f"2019-11-27T{hour}:00:00Z", '{"confirmed":true}')
        self.assertIsNone(self.refresh())
        self.catalog.assert_not_called()

    def test_reader_does_not_advance_past_writer_cutoff(self):
        from mlops.replay_training import next_training
        self.refs.write_text(json.dumps(self.payload))
        ticket = self.refresh()
        self.assertEqual(ticket, [self.run, self.cutoff])
        self.client.hset(self.key, self.cutoff, '{"confirmed":true}')
        with patch("mlops.replay_training._incoming_ready") as read:
            self.assertIsNone(next_training(self.client, self.schedule, self.ti, self.s3, ticket))
            read.assert_not_called()

    def test_reader_and_writer_must_share_the_same_read_only_directory(self):
        from mlops.replay_training import next_training
        os.environ["ML_REPLAY_CATALOG_ROOT"] = str(self.root / "another")
        with self.assertRaisesRegex(ValueError, "same per-cutoff"):
            self.refresh()
        with self.assertRaisesRegex(ValueError, "same per-cutoff"):
            next_training(self.client, self.schedule, self.ti, self.s3, [self.run, self.cutoff])
        self.catalog.assert_not_called()
        self.assertFalse(self.client.exists(self.key))


class CatalogIntegrationTests(ReplayCase):
    """Run the #498 publisher and #495 reader with the ML team's offline export."""

    def setUp(self):
        super().setUp()
        from ml.retraining.tests.test_replay_catalog import CatalogTests
        from ml.retraining import scheduled_replay as gate
        from ml.retraining.replay_handoff import handoff_paths

        f = self.fixture = CatalogTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.run = f.records["replay_run_id"]
        self.move("2019-12-01T00:00:00Z")
        self.schedule = ReplaySchedule.from_env(dict(self.env, REPLAY_RUN_ID=self.run,
                                                      REPLAY_FIRST_CUTOFF_UTC="2019-11-27T00:00:00Z"))
        os.environ.update(handoff_paths(f.root, self.run), ML_REPLAY_CATALOG_ROOT=str(f.root))
        self.enterContext(patch.object(gate, "_closed", return_value=True))
        self.enterContext(patch.object(gate, "read_live", side_effect=lambda s, model: f.live[model]))
        self.enterContext(patch.object(gate, "_validated_pair", side_effect=self.pair))
        service = self.enterContext(patch("ml.retraining.service_validation.ServiceValidation"))
        service.return_value.runtime.side_effect = lambda ctx: f.live[ctx["model"]]
        prepare = self.enterContext(patch("mlops.replay_training.prepare_due"))
        prepare.side_effect = lambda run, cutoff, s3: dict(run_id="run-" + cutoff[11:13],
                                                           input_manifests={}, input_check={})
        self.done = set()
        self.ti.get_dr_count.side_effect = lambda dag_id, run_ids=(), **kw: len(self.done.intersection(run_ids))
        self.ti.get_dagrun_state.return_value = "success"

    def pair(self, run, cutoff, plan, s3, bucket):
        return self.fixture.f.root / plan["run_id"] / "incoming", {"run_id": plan["run_id"]}, plan

    def test_three_handoffs_follow_replacement_and_rollback(self):
        from mlops.replay_training import refresh_materials, next_training

        f = self.fixture
        os.environ["ML_REPLAY_DATA_PATH"] = str(f.root / "HH" / "data.json")
        policy = f.ref("policy.json", f.policy)
        (f.root / "policy.json.sha256").write_bytes((policy["sha256"] + "\n").encode("ascii"))
        args = self.client, self.schedule, self.ti, None
        for hour in ("00", "06", "12"):
            if hour == "06":
                f.buy("conversion-2026.01.01-1", {"a": 2})
            if hour == "12":
                f.buy()
                f.ranker = b"second"
                f.rec("rec-2026.01.01-2")
            self.assertIsNone(refresh_materials(*args))
            cutoff = f"2019-11-27T{hour}:00:00Z"
            data = f.ref(hour + "/data.json", dict(f.records, cutoffs={cutoff: f.records["cutoffs"][cutoff]}))
            (f.root / hour / "data.json.sha256").write_bytes((data["sha256"] + "\n").encode("ascii"))
            ticket = refresh_materials(*args)
            self.assertEqual(ticket, [self.run, cutoff])
            spec = next_training(*args, ticket=ticket)
            sources = json.loads((f.f.root / spec["run_id"] / "incoming" / "sources.json").read_bytes())
            for model in f.live:
                self.assertEqual(sources[model]["current_version"], f.live[model]["version"])
            self.done.add(spec["run_id"])
        self.assertIsNone(refresh_materials(*args))
        self.assertFalse((f.root / "_refs").exists())
