"""Contract fixtures only; all fitting, scoring and external services stay mocked."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining import conversion_trial as trial
from ml.retraining.conversion_worker import create_worker
from ml.retraining.frozen_input import bind_selection, source_context, verify_selection
from ml.retraining.steps import run_inputs, validate_training_input
from ml.retraining.tests import test_conversion_worker as fixtures


class FrozenInputTest(unittest.TestCase):
    def setUp(self):
        # The existing fixture copies saved zero-coefficient test weights; it never fits.
        self.case = fixtures.ConversionWorkerTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root
        roster = self.root / "official-users.parquet"
        pq.write_table(pa.table({"user_id": ["synthetic-a", "synthetic-b"]}), roster)
        release = self.root / "official-release.json"
        write_json(release, {"complete": True, "modulus": 50, "sample_users": 2,
                            "user_file": {"file": roster.name, "sha256": digest(roster)}})
        write_json(self.case.samples, {**read_json(self.case.samples), "source_bundle": {
            "manifest_sha256": digest(release), "user_file_sha256": digest(roster)}})
        receipt = self.root / "current-training.json"
        write_json(receipt, {"files_sha256": {"logistic.json": digest(self.case.saved)}, "config": {
            "training_period_utc": ["2019-09-01T00:00:00Z", "2019-09-15T00:00:00Z"],
            "validation_period_utc": ["2019-09-15T00:00:00Z", "2019-10-01T00:00:00Z"]}})
        original = deepcopy(self.case.spec)
        self.frozen = {"format": "audited-official-purchase-v1", "request": original["request"],
                       "quality_audit": original["quality_audit"],
                       "official_manifest": {"path": str(release), "sha256": digest(release)},
                       "current_training": {"path": str(receipt), "sha256": digest(receipt)}}
        self.spec = {**original, "request": {**original["request"], "run_id": "rehearsal-fixture",
            "snapshot_id": "rehearsal-snapshot", "replay_run_id": "rehearsal-replay",
            "delta_versions": {"silver_behavior": 999}, "frozen_input": self.frozen},
            "quality_audit": {**original["quality_audit"], "run_id": "rehearsal-fixture",
                "snapshot_id": "rehearsal-snapshot", "delta_versions": {"silver_behavior": 999}}}
        self.refresh()
        self.before = {p: p.read_bytes() for p in (self.case.labels, self.case.confirmations,
                       self.case.snapshot / "truth.jsonl", self.case.saved)}

    def refresh(self):
        write_json(self.case.spec_path, self.spec)
        self.worker = self.case.make_worker()
        self.context = run_inputs(self.spec["request"], self.spec["quality_audit"], self.case.targets)

    def check(self):
        with patch.object(trial, "compare", side_effect=AssertionError("Do not score")):
            return self.worker.training_input(self.context)

    def test_separate_rehearsal_and_original_source_identity_without_relabeling(self):
        selected = self.check()
        self.assertEqual(selected["snapshot_id"], "rehearsal-snapshot")
        self.assertEqual(selected["replay_run_id"], "rehearsal-replay")
        self.assertEqual(selected["frozen_source"]["snapshot_id"], "fixture")
        self.assertEqual(selected["frozen_source"]["replay_run_id"], "october-synthetic")
        self.assertEqual(selected["frozen_source"]["delta_versions"], self.frozen["request"]["delta_versions"])
        self.assertEqual(validate_training_input(self.context, selected), selected)
        self.assertEqual(self.worker.directory(self.context)[0].name, "conversion_model")
        for path, original in self.before.items():
            self.assertEqual(path.read_bytes(), original)
        self.case.fit.assert_not_called()
        self.case.tree.assert_not_called()
        self.assertFalse((self.worker.directory(self.context)[0] / "candidate").exists())

    def test_source_audit_failures_and_rehearsal_audit_failures_both_stop(self):
        for where in ("source", "rehearsal"):
            for change in ({"status": "fail"}, {"failed_checks": 1}, {"snapshot_id": "wrong"},
                           {"run_id": "another"}, {"delta_versions": {"silver_behavior": 9999}}):
                spec = deepcopy(self.spec)
                audit = spec["request"]["frozen_input"]["quality_audit"] if where == "source" else spec["quality_audit"]
                audit.update(change)
                with self.subTest(where=where, change=change), self.assertRaises(ValueError):
                    run_inputs(spec["request"], spec["quality_audit"], self.case.targets)
        self.case.fit.assert_not_called()

    def test_source_cannot_change_sample_current_code_or_period(self):
        changes = [{"sample_version": "other"}, {"current_version": "other"}, {"code_version": "b" * 40},
                   {"cutoff_utc": "2019-10-28T00:00:00Z"},
                   {"evaluation_period_utc": ["2019-10-28T00:00:00Z", "2019-10-31T00:00:00Z"]}]
        for change in changes:
            context = deepcopy(self.context)
            context["frozen_input"]["request"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                source_context(context)

    def test_only_explicit_demo_purchase_mode_accepts_a_source(self):
        for change in ({"model": "rec_model"}, {"mode": "normal"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                source_context({**self.context, **change})
        context = deepcopy(self.context)
        context["frozen_input"]["request"]["frozen_input"] = {}
        with self.assertRaisesRegex(ValueError, "Nested"):
            source_context(context)

    def test_original_strict_truth_snapshot_check_is_not_bypassed(self):
        rows = pq.read_table(self.case.labels).to_pylist()
        rows[0]["snapshot_id"] = "export-id-instead-of-snapshot"
        pq.write_table(pa.Table.from_pylist(rows), self.case.labels)
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.check()
        self.case.fit.assert_not_called()

    def test_official_roster_and_manifest_are_rechecked_at_stage_boundary(self):
        selected = self.check()
        _, prepared, _, _ = self.worker.prepared(self.context)
        release = self.frozen["official_manifest"]["path"]
        from pathlib import Path
        Path(release).write_bytes(Path(release).read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "manifest checksum"):
            trial.verify_inputs(prepared)
        self.assertEqual(selected["sample_bps"], 200)

    def test_current_model_receipt_must_match_and_end_before_evaluation(self):
        from pathlib import Path
        original = read_json(Path(self.frozen["current_training"]["path"]))
        for change in ({"files_sha256": {"logistic.json": "f" * 64}}, {"config": {
            "training_period_utc": ["2019-10-01T00:00:00Z", "2019-10-28T00:00:00Z"],
            "validation_period_utc": ["2019-10-28T00:00:00Z", "2019-10-29T00:00:00Z"]}}):
            path = Path(self.frozen["current_training"]["path"])
            write_json(path, {**original, **change})
            self.frozen["current_training"]["sha256"] = digest(path)
            self.refresh()
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check()

    def test_selection_cannot_hide_original_source_or_change_actual_times(self):
        selected = self.check()
        changed = deepcopy(selected)
        changed["frozen_source"]["replay_run_id"] = "another-source"
        with self.assertRaisesRegex(ValueError, "replay_run_id"):
            verify_selection(self.context, changed)
        changed = deepcopy(selected)
        changed["last_label_confirmed_at_utc"] = "2019-10-02T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "actual source"):
            verify_selection(self.context, changed)
        with self.assertRaisesRegex(ValueError, "Unrequested"):
            verify_selection(source_context(self.context), selected)

    def test_original_non_frozen_selection_is_unchanged(self):
        source = source_context(self.context)
        plain = {"snapshot_id": "fixture"}
        self.assertIs(bind_selection(source, plain), plain)
        self.assertIs(source_context(source), source)

    def test_image_commit_fallback_matches_on_both_source_and_rehearsal(self):
        import os
        from ml.retraining.steps import training_commit
        context = deepcopy(self.context)
        context.pop("code_version")
        context["frozen_input"]["request"].pop("code_version")
        with patch.dict(os.environ, {"ML_TRAINING_GIT_COMMIT": "a" * 40}):
            actual = source_context(context)
            self.assertEqual(training_commit(actual), "a" * 40)
            context["code_version"] = training_commit(context)
            self.assertEqual(training_commit(source_context(context)), "a" * 40)

    def test_null_or_malformed_frozen_contract_is_rejected(self):
        for frozen in (None, {}, {**self.frozen, "format": "unknown"}):
            with self.subTest(frozen=frozen), self.assertRaises(ValueError):
                source_context({**self.context, "frozen_input": frozen})

    def test_roster_membership_change_is_rejected_even_with_updated_file_hash(self):
        from pathlib import Path
        release_path = Path(self.frozen["official_manifest"]["path"])
        release = read_json(release_path)
        roster = release_path.parent / release["user_file"]["file"]
        pq.write_table(pa.table({"user_id": ["synthetic-a", "outside-official-source"]}), roster)
        release["user_file"]["sha256"] = digest(roster)
        write_json(release_path, release)
        self.frozen["official_manifest"]["sha256"] = digest(release_path)
        write_json(self.case.samples, {**read_json(self.case.samples), "source_bundle": {
            "manifest_sha256": digest(release_path), "user_file_sha256": digest(roster)}})
        self.refresh()
        with self.assertRaisesRegex(ValueError, "official 2% users"):
            self.check()

    def test_registration_uses_actual_source_snapshot_and_tables_not_rehearsal_audit(self):
        # Training is replaced by the existing fixture's saved test weights.
        selected = self.worker.training_input(self.context)
        candidate = self.worker.train(self.context, selected, None)
        report = self.case.eligible(candidate)
        report.update(run_id=self.context["run_id"], current_version=self.context["current_version"])
        with patch.object(self.worker, "compare", return_value=report):
            folder, receipt = self.worker.registration_inputs(self.context, candidate)
        self.assertEqual(receipt["dataset_version"], "fixture")
        self.assertEqual(receipt["input_tables"], self.frozen["request"]["delta_versions"])
        self.assertNotEqual(receipt["input_tables"], self.context["delta_versions"])
        self.assertEqual(receipt["model_sha256"], digest(folder / "logistic.json"))

    def test_evaluation_shortage_keeps_existing_three_day_and_minimum_policy(self):
        from ml.retraining.steps import conversion_decision
        report = self.case.eligible("candidate")
        report["evaluation"]["all"]["purchase_visits"] = 99
        self.assertEqual(conversion_decision(report, self.case.targets), "defer")
        report = self.case.eligible("candidate")
        report["period_utc"] = ["2019-10-27T00:00:00Z", "2019-10-27T01:00:00Z"]
        report["decision"]["evaluation_period_utc"] = report["period_utc"]
        report["decision"]["evaluation_days_with_data"] = 1
        self.assertEqual(conversion_decision(report, self.case.targets), "defer")

    def test_cli_check_inputs_accepts_frozen_source_without_training(self):
        result = trial.execute(self.spec, self.case.snapshot, self.case.samples, None,
            self.case.targets, team_labels=self.case.labels, confirmations=self.case.confirmations,
            check_only=True, visit_close_basis="deadline")
        self.assertFalse(result["trained"] or result["published"])
        self.assertEqual(result["training_input"]["frozen_source"]["snapshot_id"], "fixture")
        self.case.fit.assert_not_called()

    def test_minimum_is_read_from_run_policy_not_hardcoded_as_one_hundred(self):
        from ml.retraining.steps import conversion_decision
        report = self.case.eligible("candidate")
        policy = deepcopy(self.case.targets)
        # Contract test values only; not a replacement for the PM's provisional setting.
        policy["T-RET-02"]["conversion_sessions_per_label"] = 10000
        self.assertEqual(conversion_decision(report, policy), "defer")
        policy["T-RET-02"]["conversion_sessions_per_label"] = 1
        self.assertEqual(conversion_decision(report, policy), "candidate")


if __name__ == "__main__":
    unittest.main()
