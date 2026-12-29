"""Check explicit shared grading rules with simulated labels."""
import unittest

from ml.llm.tests.test_selection import _example


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.labels = {"c": _example("compare", 0)["expected"], "f": _example("filter", 0)["expected"]}
        self.policy = dict(selection_sha256="test", comparison_order={"c": "any"},
                           aliases={"category": {"테스트": ["테스트용"]}, "brand": {}})

    def check(self):
        from ml.llm.comparison import check_policy

        check_policy(self.policy, self.labels, "test")

    def test_compare_direction(self):
        from ml.llm.selection import _compare

        label = self.labels["c"]
        reversed_refs = dict(label, references=label["references"][::-1])
        self.check()
        self.assertEqual(_compare(label, reversed_refs, self.policy, "any")[0], "matched")
        self.assertEqual(_compare(label, reversed_refs, self.policy, "ordered")[0], "mismatched")

    def test_only_approved_alias_matches(self):
        from ml.llm.selection import _compare

        label = self.labels["f"]
        changes = label["changes"]
        self.policy["rejected"] = {"category": ["다른 항목"], "brand": []}
        self.check()
        for term, status in (("테스트용", "matched"), ("다른 항목", "mismatched"), ("새 표현", "pending")):
            actual = dict(label, changes=[dict(changes[0], value=term), *changes[1:]])
            self.assertEqual(_compare(label, actual, self.policy)[0], status)

    def test_ambiguous_alias_rejected(self):
        self.policy["aliases"]["category"]["테스트"].append("테스트")
        with self.assertRaises(ValueError):
            self.check()

    def test_all_comparisons_require_direction(self):
        self.policy["comparison_order"].clear()
        with self.assertRaises(ValueError):
            self.check()

    def test_wrong_question_digest(self):
        self.policy["selection_sha256"] = "other"
        with self.assertRaises(ValueError):
            self.check()
