"""Synthetic calls and read-only input checks. No model or endpoint access."""
import hashlib
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from ml.llm.generation import OutputError, _parse
from ml.llm.tests.test_selection import _example


def _span(start, end):
    return dict(clock="test", start_ns=start, end_ns=end)


def _validate(raw):
    result = _parse(raw)
    if "intent" not in result:
        raise OutputError("schema.required")
    return result


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.contract = Mock(categories=set(), generation_sha256="fake", validate=_validate)
        self.rows = [_example(k, i) for k in ("situation", "filter", "follow_up", "compare") for i in range(10)]
        self.bank = dict(schema_version="llm-questions.v1", purpose="model_selection", questions=self.rows)

    def synthetic_pin(self):
        # Keep the semantic validator under test for each synthetic question set.
        digest = hashlib.sha256(json.dumps(self.bank).encode()).hexdigest()
        return patch("ml.llm.question_bank.BANK_SHA256", digest)

    def prepare(self):
        from ml.llm.comparison import prepare_inputs

        with self.synthetic_pin():
            return prepare_inputs(self.contract, json.dumps(self.bank))

    def batch(self, count=2):
        self.runs, self.receipts = {}, {}
        inputs = self.prepare()["inputs"]
        for name in "abcd"[:count]:
            events, answers = {}, {}
            for n, row in enumerate(self.rows):
                key = row["id"]
                span = _span(n * 10, n * 10 + 9)
                events[key] = dict(call_id=name + key, span=span, input_sha256=inputs[key]["sha256"],
                                   phase="warm" if n else "cold")
                answers[key] = dict(call_id=name + key, span=span.copy(), output=json.dumps(row["expected"]))
            self.runs[name] = dict(span=_span(0, 400), events=events)
            self.receipts[name] = answers

    def report(self, mode="single"):
        from ml.llm.comparison import compare

        trace = dict(mode=mode, models=self.runs)
        with self.synthetic_pin():
            result = compare(self.contract, json.dumps(self.bank), json.dumps(trace), json.dumps(self.receipts))
        return result["models"]

    def test_send_only_question_and_required_context(self):
        inputs = self.prepare()["inputs"]
        self.assertEqual(len(inputs), 40)
        for row in self.rows:
            fields = {k: row[k] for k in ("question", "previous_question") if k in row}
            self.assertEqual(inputs[row["id"]]["content"], fields)

    def test_check_bank_before_export(self):
        original = self.rows.pop()
        with self.assertRaises(ValueError):
            self.prepare()
        ref = original["expected"]["references"][0]
        for change in (dict(references=[ref]), dict(references=[ref, ref]), dict(scope="previous_query")):
            self.rows.append(dict(original, expected=dict(original["expected"], **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.prepare()
            self.rows.pop()

    def test_only_two_or_three_candidates(self):
        for n in (1, 4):
            self.batch(n)
            with self.assertRaises(ValueError):
                self.report()

    def test_all_candidates_use_both_scores(self):
        self.batch(3)
        for model in self.report().values():
            self.assertEqual(model["categories"]["exact_match_rate"]["numerator"], 10)
            self.assertEqual(model["interpretations"]["total"]["matched"], 30)
            self.assertEqual(model["attributes"]["total"], 10)

    def test_pending_and_failed_calls(self):
        self.batch()
        out = self.receipts["a"]
        out["situation-0"]["output"] = {"failure": "timeout"}
        out["filter-0"]["output"] = '{"x":1,"x":2}'
        out["filter-1"]["output"] = "{}"
        changes = deepcopy(self.rows[12]["expected"]["changes"])
        changes[0]["value"] = "별칭"
        out["filter-2"]["output"] = json.dumps(dict(self.rows[12]["expected"], changes=changes))
        row = self.report()["a"]
        self.assertEqual(row["categories"]["exact_match_rate"]["denominator"], 10)
        self.assertIsNone(row["attributes"]["accuracy"])
        self.assertIsNone(row["interpretations"]["total"]["accuracy"])
        self.assertEqual(row["json_object"]["numerator"], 38)
        self.assertEqual(row["contract_valid"]["numerator"], 37)
        self.assertEqual(row["latency"]["all"]["observed"]["n"], 40)
        self.assertEqual(row["latency"]["all"]["returned"]["n"], 39)
        self.assertIsNone(row["latency"]["cold"]["returned"])

    def test_reject_unlinked_calls(self):
        for update in (dict(call_id="bsituation-0"), dict(span=_span(0, 400)), dict(output={})):
            self.batch()
            self.receipts["a"]["situation-0"].update(update)
            with self.assertRaises(ValueError):
                self.report("group")

    def test_missing_row_aborts_comparison(self):
        self.batch()
        self.receipts["a"].pop("filter-0")
        with self.assertRaises(ValueError):
            self.report()

    def test_reject_wrong_input_hash(self):
        self.batch()
        self.runs["a"]["events"]["filter-0"]["input_sha256"] = "bad"
        with self.assertRaises(ValueError):
            self.report()

    def test_overlap_and_reversed_completion_only_in_group(self):
        self.batch()
        self.receipts["b"] = dict(reversed(self.receipts["b"].items()))
        for rows in (self.runs["b"]["events"], self.receipts["b"]):
            rows["situation-1"]["span"] = _span(0, 9)
        with self.assertRaises(ValueError):
            self.report()
        self.assertEqual(self.report("group")["b"]["latency"]["all"]["observed"]["median_ms"], "0.000009")


class PinnedComparisonTest(unittest.TestCase):
    def test_changed_bank_is_rejected_before_inputs_or_score(self):
        from ml.llm.comparison import BANK, compare, prepare_inputs

        changed = BANK.read_bytes().decode() + " "
        with self.assertRaisesRegex(ValueError, "selection_sha256 mismatch"):
            prepare_inputs(None, changed)
        with self.assertRaisesRegex(ValueError, "selection_sha256 mismatch"):
            compare(None, changed, "{}", "{}")
