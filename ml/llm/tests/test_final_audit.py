"""Synthetic traces only. No evaluation answers or model calls."""
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from ml.llm.generation import _parse
from ml.llm.tests.test_selection import _example


def fixture():
    kinds = ("situation", "filter", "follow_up", "compare")
    rows = [_example(k, i) for k in kinds for i in range(20)]
    trace = {}
    for row in rows:
        raw = json.dumps({"question": row["question"]}, separators=(",", ":"))
        if "previous_question" in row:
            raw = json.dumps(dict(question=row["question"], previous_question=row["previous_question"]),
                             separators=(",", ":"), ensure_ascii=False)
        import hashlib
        trace[row["id"]] = dict(input_sha256=hashlib.sha256(raw.encode()).hexdigest(),
                                products=[{"id": "item", "evidence": "e"}], elapsed_ms=5000,
                                output=json.dumps(row["expected"]), screen="products",
                                fixed=False, call_id=row["id"])
    modes = {}
    for mode in ("rule", "base", "lora"):
        records = deepcopy(trace)
        for record in records.values():
            record["call_id"] = mode + record["call_id"]
        modes[mode] = dict(version=mode, rows=records)
    return rows, modes


class FinalTest(unittest.TestCase):
    def setUp(self):
        self.contract = Mock(validate=_parse, categories=set())
        self.questions, self.modes = fixture()
        self.target = self.modes["base"]["rows"]

    def evaluate(self):
        from ml.llm.final_audit import evaluate
        return evaluate(self.contract, self.questions, self.modes)["base"]

    def test_no_response_counts_even_on_failure(self):
        self.target["filter-0"].update(screen="no_response", output={"failure": "timeout"})
        result = self.evaluate()["total"]
        self.assertEqual((result["no_response"]["numerator"], result["success"]["denominator"]), (1, 80))

    def test_validation_and_display_are_separate(self):
        self.target["compare-0"].update(screen="products", fixed=True, output="invalid")
        result = self.evaluate()["by_kind"]["compare"]
        self.assertEqual((result["fixed"]["numerator"], result["success"]["numerator"]), (1, 19))

    def test_unresolved_alias_keeps_score_pending(self):
        entry = self.target["filter-0"]
        entry["output"] = entry["output"].replace("테스트".encode("unicode_escape").decode(), "other")
        self.assertIsNone(self.evaluate()["total"]["success"]["value"])

    def test_unjustified_clarification_not_success(self):
        self.target["filter-0"]["screen"] = "clarification"
        self.assertEqual(self.evaluate()["by_kind"]["filter"]["success"]["numerator"], 19)

    def test_out_of_scope_requires_clarification(self):
        self.target["situation-0"]["screen"] = "clarification"
        self.assertEqual(self.evaluate()["by_kind"]["situation"]["clarification"]["numerator"], 1)

    def test_time_cutoff(self):
        self.target["filter-1"]["elapsed_ms"] = 5001
        self.assertEqual(self.evaluate()["total"]["over_5000_ms"], 1)

    def test_reused_version_is_not_a_comparison(self):
        self.modes["lora"]["version"] = self.modes["base"]["version"]
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_missing_observation_cannot_count_as_timely(self):
        self.target["filter-0"].update(screen="no_response", elapsed_ms=10, output={"failure": "failed"})
        result = self.evaluate()["total"]
        self.assertFalse(result["within_5000_ms"])
        self.assertEqual(result["over_5000_ms"], 0)

    def test_optional_category_and_wrong_category(self):
        q = self.questions[0]
        q.update(required=["a"], optional=["b"])
        row = self.target[q["id"]]
        row["output"] = json.dumps(dict(q["expected"], categories=["b", "a"]))
        self.assertEqual(self.evaluate()["questions"][q["id"]]["status"], "matched")
        row["output"] = json.dumps(dict(q["expected"], categories=["a", "c"]))
        self.assertEqual(self.evaluate()["questions"][q["id"]]["status"], "mismatched")

    def test_seat_unit_alias_is_limited_to_seats(self):
        q = next(q for q in self.questions if q["kind"] == "filter")
        change = q["expected"]["changes"][1]
        change.update(name="좌석 수", unit="개", value="3")
        actual = deepcopy(q["expected"])
        actual["changes"][1]["unit"] = "인"
        self.target[q["id"]]["output"] = json.dumps(actual)
        self.assertEqual(self.evaluate()["questions"][q["id"]]["status"], "matched")
        change["name"] = actual["changes"][1]["name"] = "수량"
        self.target[q["id"]]["output"] = json.dumps(actual)
        self.assertNotEqual(self.evaluate()["questions"][q["id"]]["status"], "matched")

    def test_incomplete_or_incomparable_runs(self):
        for field, value in (("products", []), ("elapsed_ms", True), ("input_sha256", "stale"),
                             ("call_id", "rulefilter-0"), ("fixed", 1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.target["filter-0"][field] = value
                self.evaluate()
            self.questions, self.modes = fixture()
            self.target = self.modes["base"]["rows"]

    def test_missing_question(self):
        del self.target["compare-0"]
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_wrong_question_bank(self):
        from ml.llm.final_audit import read_questions
        with self.assertRaises(ValueError):
            read_questions(self.contract, b"{}")


class RecoveryTest(unittest.TestCase):
    def sample(self):
        tests = {}
        for case in ("timeout", "invalid", "unknown", "reason_error"):
            tests[case] = dict(elapsed_ms=5000, dictionary=case != "reason_error",
                               screen="clarification" if case == "unknown" else "products",
                               fixed=case == "reason_error", before=["p"], after=["p"] if case != "unknown" else [],
                               interpretation_ms=3001 if case == "timeout" else 200,
                               interpretation="bad" if case == "invalid" else "{}")
        tests["timeout"]["interpretation"] = None
        return tests

    def test_required_failover_cases(self):
        from ml.llm.final_audit import recoveries
        self.assertTrue(all(recoveries(Mock(validate=_parse), self.sample()).values()))

    def test_fallback_preserves_control_order_and_isolates_reason_failure(self):
        from ml.llm.final_audit import recoveries
        tests = self.sample()
        for case in ("timeout", "invalid"):
            tests[case].update(before=["p", "q"], after=["q", "p"])
        tests["reason_error"]["dictionary"] = True
        tests["unknown"]["fixed"] = True
        self.assertFalse(any(recoveries(Mock(validate=_parse), tests).values()))

    def test_numeric_flags_are_not_boolean_evidence(self):
        from ml.llm.final_audit import recoveries
        tests = self.sample()
        tests["invalid"]["fixed"] = 1
        with self.assertRaises(ValueError):
            recoveries(Mock(validate=_parse), tests)

    def test_deadline_requires_actual_absence_at_exactly_three_seconds(self):
        from ml.llm.final_audit import recoveries
        cases = self.sample()
        cases["timeout"]["interpretation_ms"] = 3000
        self.assertTrue(recoveries(Mock(validate=_parse), cases)["timeout"])
        cases["timeout"]["interpretation"] = "{}"
        self.assertFalse(recoveries(Mock(validate=_parse), cases)["timeout"])

    def test_cannot_claim_recovery_from_healthy_call(self):
        from ml.llm.final_audit import recoveries
        tests = self.sample()
        tests["invalid"]["interpretation"] = "{}"
        tests["timeout"]["interpretation_ms"] = 2999
        tests["unknown"]["elapsed_ms"] = 5001
        tests["reason_error"]["after"] = ["different"]
        self.assertFalse(any(recoveries(Mock(validate=_parse), tests).values()))
