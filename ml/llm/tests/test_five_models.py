"""Synthetic comparison against one question bank, without endpoints or inference."""

import unittest
from copy import deepcopy

from ml.llm.tests import test_comparison


class FiveModelsTest(unittest.TestCase):
    def setUp(self):
        self.case = test_comparison.ComparisonTest()
        self.case.setUp()
        self.case.batch(3)
        self.add_model("d")
        self.add_model("e")

    def add_model(self, name):
        run = deepcopy(self.case.runs["a"])
        data = deepcopy(self.case.receipts["a"])
        for key, event in run["events"].items():
            event["call_id"] = data[key]["call_id"] = name + key
        self.case.runs[name] = run
        self.case.receipts[name] = data

    def test_one_five_model_report_matches_smaller_reports(self):
        together = self.case.report()
        self.assertEqual(len(together), 5)
        self.assertEqual(sum(row["contract_valid"]["denominator"] for row in together.values()), 200)
        runs, receipts = self.case.runs, self.case.receipts
        for models in ("ab", "cde", "ace", "bd"):
            self.case.runs = {key: runs[key] for key in models}
            self.case.receipts = {key: receipts[key] for key in models}
            self.assertEqual(self.case.report(), {key: together[key] for key in models})

    def test_incomplete_or_extra_set_rejected(self):
        self.add_model("f")
        with self.assertRaises(ValueError):
            self.case.report()

    def test_last_model_requires_all_forty_responses(self):
        self.case.receipts["e"].popitem()
        with self.assertRaises(ValueError):
            self.case.report()

    def test_cross_model_reused_call_rejected(self):
        key = next(iter(self.case.receipts["a"]))
        self.case.receipts["e"][key]["call_id"] = "a" + key
        self.case.runs["e"]["events"][key]["call_id"] = "a" + key
        with self.assertRaises(ValueError):
            self.case.report()

    def test_last_model_same_warmup_boundary(self):
        key = next(iter(self.case.receipts["e"]))
        self.case.runs["e"]["events"][key]["phase"] = "warm"
        with self.assertRaises(ValueError):
            self.case.report()

    def test_last_model_changed_question_rejected(self):
        key = next(iter(self.case.receipts["e"]))
        self.case.runs["e"]["events"][key]["input_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.case.report()

    def test_timeout_stays_in_denominator(self):
        for key in list(self.case.receipts["e"])[:3]:
            self.case.receipts["e"][key]["output"] = {"failure": "timeout"}
        model = self.case.report()["e"]
        self.assertEqual(model["contract_valid"]["numerator"], 37)
        self.assertEqual(model["contract_valid"]["denominator"], 40)
