"""Offline regression cases for the chat response and independent measurement ledger."""
import unittest
from copy import deepcopy

from ml.llm.tests.test_final_audit import fixture


class ChatCapture(unittest.TestCase):
    def setUp(self):
        self.request = {"question": "가방"}
        self.row = dict(
            call_id="r", content=self.request, elapsed_ms=23.2,
            output='{"intent":"filter"}',
            reply=dict(request_id="r", mode="model", ids=["1"], reasons={"1": "근거"},
                       message="상품", explanation_fallback=False,
                       products=[dict(id="1", price="5.00")]),
            log=dict(question="가방", outcome="model", mode="model", elapsed_ms=21.25,
                     request_at="2026-01-01T00:00:00.000Z", intent="filter", shown=[["1","5.00"]]),
            evidence=dict(schema_version="evidence.v1", request_at_utc="2026-01-01T00:00:00.000Z",
                          intent="filter", products=[dict(product_id="1", category_key="가방",
                          facts=[dict(kind="price", datum={"value":"5.00"})])]))

    def convert(self):
        from ml.llm.chat_capture import convert
        return convert(self.row, self.request)

    def test_fractional_duration_rounds_up(self):
        self.row["elapsed_ms"] = 5000.01
        self.assertEqual(self.convert()["elapsed_ms"], 5001)

    def test_cannot_reconstruct_raw_output(self):
        del self.row["output"]
        with self.assertRaises(ValueError):
            self.convert()

    def test_rank_price_id_or_clock_conflict(self):
        original = deepcopy(self.row)
        for k,v in (("shown", [["1","7"]]), ("outcome", "local"), ("elapsed_ms", 99)):
            self.row = deepcopy(original)
            self.row["log"][k] = v
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.convert()

    def test_previous_turn_mismatch(self):
        self.row["content"] = dict(question="가방", previous_question="old")
        with self.assertRaises(ValueError):
            self.convert()

    def test_explanation_fallback_not_interpreter_failure(self):
        self.row["reply"]["explanation_fallback"] = True
        self.assertTrue(self.convert()["fixed"])

    def test_changed_evidence(self):
        self.row["evidence"]["products"][0]["facts"][0]["datum"]["value"] = "7"
        with self.assertRaises(ValueError):
            self.convert()

    def test_lost_response_stays_in_denominator(self):
        self.row.update(reply=None, log=None, output={"failure":"timeout"})
        self.assertEqual(self.convert()["screen"], "no_response")

    def test_clarification_without_visible_items(self):
        self.row.update(reply=dict(mode="clarify", ids=[], message="다시 말씀해 주세요"), evidence=None)
        self.row["log"].update(outcome="clarify", shown=[])
        self.assertEqual(self.convert()["screen"], "clarification")

    def test_missing_rule_trace(self):
        from ml.llm.chat_capture import score
        rows, modes = fixture()
        with self.assertRaises(ValueError):
            score(None, rows, modes)

    def test_wrong_request_id(self):
        self.row["reply"]["request_id"] = "wrong"
        with self.assertRaises(ValueError):
            self.convert()

    def test_wrong_worker_request_id_even_on_missing_response(self):
        self.row["log"]["request_id"] = "another"
        for response in (self.row["reply"], None):
            self.row["reply"] = response
            with self.subTest(reply=bool(response)), self.assertRaises(ValueError):
                self.convert()

    def test_unrelated_evidence_cannot_be_hidden_by_timeout(self):
        self.row["reply"] = None
        self.row["evidence"]["request_at_utc"] = "2025-01-01T00:00:00.000Z"
        with self.assertRaises(ValueError):
            self.convert()

    def test_clarification_cannot_display_products(self):
        self.row["reply"].update(mode="clarify", ids=[])
        self.row["log"].update(outcome="clarify", shown=[])
        with self.assertRaises(ValueError):
            self.convert()

    def test_measured_request_requires_an_independent_match(self):
        from ml.llm.chat_capture import verify_trace
        with self.assertRaises(ValueError):
            verify_trace(self.row, "base-v1")

    def test_measured_trace_matches_content_version_and_time(self):
        from ml.llm.chat_capture import verify_trace, _digest
        trace = dict(request_id="r", version="v", previous_applied=False,
                     interpretation_ms=15, row_sha256=_digest(self.row))
        original = dict(self.row, trace=trace)
        self.assertEqual(verify_trace(original, "v"), self.row)
        for key, value in (("request_id", "another"), ("version", "other"), ("previous_applied", True),
                           ("row_sha256", "a"*64), ("interpretation_ms", 24)):
            changed = dict(original, trace=dict(trace, **{key: value}))
            with self.subTest(field=key), self.assertRaises(ValueError):
                verify_trace(changed, "v")

    def test_follow_up_and_late_model_reply(self):
        from ml.llm.chat_capture import verify_trace, _digest
        self.row["content"]["previous_question"] = "이전"
        self.row["elapsed_ms"] = 4500
        self.row["log"]["elapsed_ms"] = 4100
        trace = dict(request_id="r", version="v", previous_applied=True,
                     interpretation_ms=3000, row_sha256=_digest(self.row))
        self.assertEqual(verify_trace(dict(self.row, trace=trace), "v"), self.row)
        for change in (dict(previous_applied=False), dict(interpretation_ms=3000.1)):
            with self.assertRaises(ValueError):
                verify_trace(dict(self.row, trace=dict(trace, **change)), "v")

    def test_reject_inconsistent_intent(self):
        self.row["output"] = '{"intent":"compare"}'
        with self.assertRaises(ValueError):
            self.convert()

    def test_displayed_fallback_disagrees_with_log(self):
        self.row["log"]["reason_failures"] = ["missing"]
        with self.assertRaises(ValueError):
            self.convert()

    def test_fallback_cannot_pass_as_valid_model_output(self):
        from ml.llm.chat_capture import convert
        self.row["log"].update(mode="fallback", outcome="fallback", interpret_error="TimeoutError")
        self.row["reply"]["mode"] = "fallback"
        with self.assertRaises(ValueError):
            convert(self.row, self.request)

    def test_empty_response_distinct_from_question(self):
        self.row["reply"].update(ids=[], reasons={}, products=[])
        self.row["log"]["shown"] = []
        self.row["evidence"] = None
        self.assertEqual(self.convert()["screen"], "empty")


class PairedVisits(unittest.TestCase):
    def setUp(self):
        self.runs = {}
        for flag in ("off", "on"):
            batch = dict(batch_id=flag, replay_run_id="r", start="2026-01-01T00:00:00Z",
                         end="2026-01-01T00:01:00Z")
            ids = [str(i) for i in range(20)]
            key = dict(batch_id=flag, replay_run_id="r")
            ledger = dict(**key, rows=[dict(visit_id=i, started_at=batch["start"]) for i in ids])
            screens = dict(**key, rows=[dict(visit_id=i, outcome="shown", elapsed_ms=2500) for i in ids])
            self.runs[flag] = dict(batch=batch, ledger=ledger, screens=screens, workload_sha256="a"*64)

    def pair(self):
        from ml.llm.chat_capture import compare_home
        return compare_home(self.runs)

    def test_late_and_invisible_are_counted(self):
        for row, kind in zip(self.runs["on"]["screens"]["rows"], ["hidden","timeout","previous_only"]):
            row.update(outcome=kind, elapsed_ms=None)
        r = self.pair()
        self.assertEqual(r["on"]["over_2500_ms"], 3)
        self.assertFalse(r["on"]["within_target"])
        self.assertTrue(r["off"]["within_target"])

    def test_different_workload(self):
        self.runs["on"]["workload_sha256"] = "b"*64
        with self.assertRaises(ValueError):
            self.pair()

    def test_copied_batch(self):
        self.runs["on"] = self.runs["off"]
        with self.assertRaises(ValueError):
            self.pair()
