"""Synthetic screen observations, with no network or model calls."""
from hashlib import sha256
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.llm.generation import _parse
from ml.llm.tests import test_final_audit


class ServerFaultTests(TestCase):
    def setUp(self):
        self.legacy = test_final_audit.RecoveryTest().sample()
        self.proof = Mock()
        self.proof.read_bytes.return_value = b"simulated stop"
        self.digest = sha256(self.proof.read_bytes.return_value).hexdigest()
        self.off = dict(self.legacy["timeout"], interpretation_ms=0, fixed=True, model_interpretation_called=False,
                        server_running=False, outage_sha256=self.digest)
        self.records = dict(server_off=self.off)
        for key in ("unknown", "reason_error"):
            self.records[key] = dict(self.legacy[key], dictionary=True, interpretation=None,
                                     model_interpretation_called=False)
        self.records["reason_error"]["explanation_failed"] = True

    def result(self, mode="mock"):
        from ml.llm.final_audit import fault_report
        return fault_report(Mock(validate=_parse), self.records, mode, self.proof)

    def test_immediate_outage_not_timeout(self):
        out = self.result()
        self.assertTrue(out["cases"]["server_off"])
        self.assertEqual(out["details"]["server_off"]["screen"], "products")
        self.assertEqual(out["details"]["server_off"]["elapsed_ms"], 5000)
        self.assertEqual(out["summary"]["passed"]["numerator"], 3)
        self.assertEqual(out["summary"]["fixed"]["numerator"], 2)
        self.assertEqual(out["summary"]["fixed"]["denominator"], 3)
        self.assertTrue(out["summary"]["complete"])
        self.assertNotIn("before", out["details"]["server_off"])

    def test_old_mock_retains_four_cases_but_incomplete(self):
        self.records = self.legacy
        self.proof = None
        out = self.result()
        self.assertEqual(len(out["cases"]), 4)
        self.assertFalse(out["summary"]["complete"])
        self.assertFalse(out["summary"]["all_passed"])

    def test_measured_requires_outage(self):
        self.records = self.legacy
        with self.assertRaisesRegex(ValueError, "server_off"):
            self.result("measured")

    def test_running_server_or_model_response_is_not_an_outage(self):
        for change in (dict(server_running=True), dict(interpretation="{}"), dict(dictionary=False)):
            with self.subTest(change=change), patch.dict(self.off, change):
                self.assertFalse(self.result()["cases"]["server_off"])

    def test_outage_proof_required(self):
        for change in (dict(server_running=0), dict(outage_sha256="bad"), dict(outage_sha256=None)):
            with self.subTest(change=change), patch.dict(self.off, change), self.assertRaises(ValueError):
                self.result()
        del self.off["outage_sha256"]
        with self.assertRaises(ValueError):
            self.result()

    def test_empty_or_different_display_fails(self):
        for change in (dict(after=[]), dict(after=["other"]), dict(screen="clarification"),
                       dict(before=["a", "b"], after=["b", "a"])):
            with self.subTest(change=change), patch.dict(self.off, change):
                self.assertFalse(self.result()["cases"]["server_off"])

    def test_deadline_and_fixed_counts_independent(self):
        self.off["elapsed_ms"] = 5001
        out = self.result()
        self.assertFalse(out["summary"]["all_passed"])
        self.assertEqual(out["summary"]["over_5000_ms"], 1)
        self.assertEqual(out["summary"]["fixed"]["numerator"], 2)
        self.assertEqual(out["summary"]["passed"]["numerator"], 2)

    def test_nonresponse_not_counted_as_fixed_display(self):
        self.off.update(screen="no_response", after=[])
        out = self.result()
        self.assertFalse(out["cases"]["server_off"])
        self.assertEqual(out["summary"]["fixed"]["numerator"], 1)
        self.assertEqual(out["summary"]["screens"]["no_response"], 1)

    def test_unsupported_screen_rejected(self):
        self.off["screen"] = "wrong"
        with self.assertRaises(ValueError):
            self.result()

    def test_measured_records_keep_source_and_mode(self):
        out = self.result("measured")
        self.assertEqual(out["details"]["server_off"]["outage_sha256"], self.digest)
        self.assertTrue(out["summary"]["all_passed"])

    def test_timeout_cannot_enter_service_totals(self):
        self.records["timeout"] = self.legacy["timeout"]
        with self.assertRaises(ValueError):
            self.result("measured")

    def test_reason_failure_still_uses_dictionary_and_fixed_text(self):
        row = self.records["reason_error"]
        for change in (dict(dictionary=False), dict(interpretation="{}"), dict(fixed=False), dict(after=["x"])):
            with self.subTest(change=change), patch.dict(row, change):
                self.assertFalse(self.result()["cases"]["reason_error"])

    def test_unknown_requires_local_clarification_without_products(self):
        row = self.records["unknown"]
        for change in (dict(interpretation="{}"), dict(dictionary=False), dict(after=["p"]), dict(fixed=True)):
            with self.subTest(change=change), patch.dict(row, change):
                self.assertFalse(self.result()["cases"]["unknown"])

    def test_no_attempt_at_model_interpretation_even_when_answer_is_null(self):
        for name, row in self.records.items():
            with self.subTest(case=name), patch.dict(row, model_interpretation_called=True):
                self.assertFalse(self.result()["cases"][name])

    def test_missing_explanation_attempt_is_not_a_failure_test(self):
        self.records["reason_error"]["explanation_failed"] = False
        self.assertFalse(self.result()["cases"]["reason_error"])

    def test_bad_stage_duration_and_duplicate_products_are_rejected(self):
        for change in (dict(interpretation_ms=5001), dict(after=["p", "p"]), dict(dictionary=1)):
            with self.subTest(change=change), patch.dict(self.off, change), self.assertRaises(ValueError):
                self.result()

    def test_changed_outage_source(self):
        self.proof.read_bytes.return_value = b"unrelated log"
        with self.assertRaisesRegex(ValueError, "outage"):
            self.result("measured")

    def test_measured_needs_source_bytes(self):
        self.proof = None
        with self.assertRaisesRegex(ValueError, "outage"):
            self.result("measured")
