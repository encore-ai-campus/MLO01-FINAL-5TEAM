"""Read-only current-version checks against a synthetic MLflow registry."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

from ml.llm import adapter_gate as gate
from ml.llm.tests.test_adapter_gate import metrics


class VersionTests(TestCase):
    def setUp(self):
        self.parts = dict(base_sha256="a"*64, prompt_sha256="b"*64, generation_sha256="c"*64)
        self.plan = dict(context=self.parts, candidate_adapter_sha256="d"*64,
                         previous_bundle_sha256="e"*64, probe_questions_sha256="f"*64)
        self.prior = self.plan["previous_bundle_sha256"]
        self.candidate = gate._candidate_digest(self.plan)
        self.report = dict(previous_bundle_sha256=self.prior, candidate_bundle_sha256=self.candidate,
                           run_sha256="1"*64, decision="eligible_for_review",
                           models=dict(base=metrics(4, 10, 5, 10), candidate=metrics(6, 10, 5, 10)))
        self.receipt = dict(model_name="offline", registration=dict(version="7", scope="situation",
                            bundle_sha256=self.candidate), bundle=dict(self.parts, adapter_sha256="d"*64),
                            decision=self.report["decision"], run_sha256=self.report["run_sha256"])
        self.client = Mock(spec_set=["get_model_version_by_alias", "get_model_version", "get_run"])
        self.old = self.row("3", self.prior)
        self.new = self.row("7", self.candidate)
        self.client.get_model_version.return_value = self.new
        self.client.get_run.side_effect = lambda rid: NS(info=NS(run_id=rid, status="FINISHED",
                                                                  artifact_uri="file:///fake/"+rid))
        self.current(self.old)

    def row(self, number, digest):
        tags = dict(bundle_sha256=digest, scope="situation", training_sha256="4"*64, run_sha256=self.report["run_sha256"],
                    decision=self.report["decision"])
        return NS(name="offline", version=number, status="READY", run_id="run"+number, tags=tags,
                  source="file:///fake/run"+number+"/bundle")

    def current(self, row):
        self.client.get_model_version_by_alias.return_value = row

    def audit(self):
        from ml.llm.current_version import CurrentAudit
        data = dict(plan=self.plan, report=self.report, training_sha256="4"*64)
        return CurrentAudit(self.client, "chosen", self.receipt, data)

    def probe(self, phase, passed=True):
        return dict(stage=phase, bundle_sha256=self.prior if phase == "restored" else self.candidate,
                    questions_sha256=self.plan["probe_questions_sha256"], response_sha256="2"*64, passed=passed)

    def ready(self):
        audit = self.audit()
        self.assertEqual(audit.before(self.probe("before"))["status"], "precheck_passed")
        self.current(self.new)
        return audit

    def test_exact_threshold_and_previous_version_read(self):
        audit = self.ready()
        record = audit.after(self.probe("after"))
        self.assertEqual(record["status"], "candidate_verified")
        self.assertEqual([v["version"] for v in record["observations"]], ["3", "7"])
        self.client.get_model_version_by_alias.assert_called_with("offline", "chosen")

    def test_already_active_candidate_not_a_switch(self):
        self.current(self.new)
        with self.assertRaises(ValueError):
            self.audit().before(self.probe("before"))

    def test_unchanged_alias_cannot_prove_switch(self):
        audit = self.ready()
        self.current(self.old)
        with self.assertRaises(ValueError):
            audit.after(self.probe("after"))

    def test_candidate_digest_alone_is_not_version_identity(self):
        audit = self.ready()
        self.current(self.row("8", self.candidate))
        with self.assertRaises(ValueError):
            audit.after(self.probe("after"))

    def test_failed_probe_then_restored(self):
        audit = self.ready()
        self.assertEqual(audit.after(self.probe("after", False))["status"], "rollback_required")
        self.current(self.old)
        result = audit.restored(self.probe("restored"))
        self.assertEqual(result["status"], "rollback_verified")
        self.assertEqual([v["version"] for v in result["observations"]], ["3", "7", "3"])

    def test_timeout_and_wrong_restored_version(self):
        audit = self.ready()
        self.assertEqual(audit.after(None)["status"], "rollback_required")
        self.current(self.row("9", self.prior))
        with self.assertRaises(ValueError):
            audit.restored(self.probe("restored"))

    def test_failed_restored_probe_not_verified(self):
        audit = self.ready()
        audit.after(None)
        self.current(self.old)
        result = audit.restored(self.probe("restored", False))
        self.assertEqual(result["status"], "rollback_unverified")

    def test_previous_questions_required(self):
        audit = self.ready()
        with self.assertRaises(ValueError):
            audit.after(dict(self.probe("after"), questions_sha256="0"*64))

    def test_wrong_stage_or_repeat(self):
        audit = self.ready()
        with self.assertRaises(ValueError):
            audit.restored(self.probe("restored"))
        audit.after(self.probe("after"))
        with self.assertRaises(ValueError):
            audit.after(self.probe("after"))

    def test_failed_precheck_never_allows_switch(self):
        audit = self.audit()
        self.assertEqual(audit.before(self.probe("before", False))["status"], "blocked")
        self.current(self.new)
        with self.assertRaises(ValueError):
            audit.after(self.probe("after"))

    def decide(self, decision):
        self.report["decision"] = self.receipt["decision"] = self.new.tags["decision"] = decision
        audit = self.audit()
        audit.before(None)
        return audit

    def test_keep_with_precision_drop(self):
        self.report["models"]["candidate"] = metrics(8, 10, 4, 10)
        audit = self.decide("keep")
        self.assertEqual(audit.after(None)["status"], "keep_verified")

    def test_keep_detects_version_drift(self):
        self.report["models"]["candidate"] = metrics(5, 10, 6, 10)
        audit = self.decide("keep")
        self.current(self.new)
        with self.assertRaises(ValueError):
            audit.after(None)

    def test_invalid_response_hold_separate_from_keep(self):
        self.report["models"]["candidate"]["failures"] = {"schema.uniqueItems": 2}
        audit = self.decide("hold")
        self.assertEqual(audit.after(None)["status"], "hold_verified")

    def test_forged_gain_cannot_override_margin(self):
        self.report["models"]["candidate"] = metrics(5, 10, 10, 10)
        with self.assertRaises(ValueError):
            self.audit().before(self.probe("before"))

    def test_foreign_or_unready_version_rejected(self):
        for update in [dict(name="other"), dict(status="PENDING_REGISTRATION"),
                       dict(source="file:///wrong"), dict(run_id="other"), dict(version="0")]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.current(NS(**(vars(self.old) | update)))
                self.audit().before(self.probe("before"))

    def test_tampered_receipt_or_registry_tags(self):
        old = deepcopy(self.receipt)
        for key in ("decision", "run_sha256"):
            self.receipt = dict(old, **{key: "other"})
            with self.assertRaises(ValueError):
                self.audit().before(self.probe("before"))
        self.receipt = old
        self.new.tags["run_sha256"] = "7"*64
        with self.assertRaises(ValueError):
            self.audit().before(self.probe("before"))

    def test_missing_current_alias_cannot_use_latest_candidate(self):
        self.client.get_model_version_by_alias.side_effect = LookupError
        with self.assertRaises(LookupError):
            self.audit().before(self.probe("before"))

    def test_comparison_tag_drift_after_precheck(self):
        audit = self.ready()
        self.new.tags["run_sha256"] = "0"*64
        with self.assertRaises(ValueError):
            audit.after(self.probe("after"))

    def test_candidate_cannot_reference_another_training_set(self):
        from ml.llm.current_version import CurrentAudit
        comparison = dict(plan=self.plan, report=self.report, training_sha256="4"*64)
        self.new.tags["training_sha256"] = "5"*64
        with self.assertRaises(ValueError):
            CurrentAudit(self.client, "chosen", self.receipt, comparison)

    def test_output_mutation_cannot_change_previous(self):
        audit = self.audit()
        out = audit.before(self.probe("before"))
        out["observations"][0]["version"] = "9"
        self.current(self.new)
        self.assertEqual(audit.after(self.probe("after"))["observations"][0]["version"], "3")

    def test_changed_task_inputs_rejected_before_registry_access(self):
        from ml.llm.tracked_cycle import Training, audit_current
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "attempt"
            folder.mkdir()
            (folder / "spec.json").write_bytes(b"{}")
            task = Training(folder.parent, folder, folder, "a"*64, "b"*64)
            with self.assertRaisesRegex(ValueError, "specification"):
                audit_current(task, self.client, "chosen", self.receipt)
        self.assertFalse(self.client.mock_calls)

    def test_changed_current_run_and_invalid_alias(self):
        from ml.llm.current_version import CurrentAudit
        with self.assertRaises(ValueError):
            CurrentAudit(self.client, "", self.receipt, dict(plan=self.plan, report=self.report))
        self.client.get_run.return_value = NS(info=NS(run_id="run7", status="FAILED"))
        self.client.get_run.side_effect = None
        with self.assertRaises(ValueError):
            self.audit()
