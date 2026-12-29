"""가상 집계로 어댑터 판정 경계만 확인한다. 원본 연동 시험은 adapter_checks에서 한다."""
from fractions import Fraction
from importlib.util import find_spec
import unittest


def metrics(hits, required, allowed, predicted):
    def ratio(n, d):
        return {"numerator": n, "denominator": d, "value": n / d if d else None}

    return {"group_accuracy": ratio(hits, required), "precision": ratio(allowed, predicted),
            "failures": {}}


class AdapterDecisionTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("ml.llm.adapter_gate"), "adapter gate missing")
        self.models = {"base": metrics(2, 10, 2, 2), "candidate": metrics(3, 10, 3, 3)}

    def decide(self, margin):
        from ml.llm.adapter_gate import _metric_decision

        return _metric_decision(self.models, margin)

    def test_exact_boundary_uses_counts_not_subtracted_floats(self):
        self.assertLess(0.3 - 0.2, 0.1)
        self.assertEqual(self.decide(Fraction(1, 10)), ("eligible_for_review", "both_conditions"))

    def test_higher_margin_keeps_previous(self):
        self.assertEqual(self.decide(Fraction(101, 1000)), ("keep", "insufficient_gain"))

    def test_no_approval_has_no_default(self):
        self.assertEqual(self.decide(None), ("hold", "unapproved_margin"))

    def test_accuracy_gain_cannot_offset_precision_drop(self):
        self.models["candidate"] = metrics(3, 10, 3, 4)
        self.assertEqual(self.decide(Fraction(1, 10)), ("keep", "precision_drop"))

    def test_missing_required_denominator_holds(self):
        self.models = {side: metrics(0, 0, 2, 3) for side in self.models}
        self.assertEqual(self.decide(Fraction(1, 10)), ("hold", "accuracy_undefined"))

    def test_either_undefined_precision_holds(self):
        for side in self.models:
            initial = self.models[side]
            with self.subTest(side=side):
                self.models[side] = metrics(0, 10, 0, 0)
                self.assertEqual(self.decide(Fraction(1, 10)), ("hold", "precision_undefined"))
            self.models[side] = initial

    def test_either_side_failure_prevents_a_positive_decision(self):
        for metrics_row in self.models.values():
            metrics_row["failures"] = {"timeout": 1}
            self.assertEqual(self.decide(Fraction(1, 10)), ("hold", "invalid_responses"))
            metrics_row["failures"] = {}
