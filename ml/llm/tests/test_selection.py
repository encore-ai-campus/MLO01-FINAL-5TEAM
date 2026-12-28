"""Synthetic question and output fixtures. No models, verification files or services."""
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from ml.llm.generation import OutputError, _parse


def _change(field, name, value, action="set"):
    return dict(field=field, name=name, action=action, operator="eq", value=value, unit=None, upper=None)


def _example(kind, n):
    expected = dict(schema_version="interpretation.v1", intent=kind, scope="catalog", categories=[],
                    changes=[], references=[], sort="relevance")
    qid = f"{kind}-{n}"
    row = dict(kind=kind, id=qid, question=qid, expected=expected, human_checked=True, source="human")
    if kind == "situation":
        row.update(required=[], optional=[])
    if kind == "filter":
        expected["changes"] = [_change("category", None, "테스트"), _change("attribute", "색", "흰색"),
                               _change("attribute", "재질", "면")]
    if kind in ("follow_up", "compare"):
        row["previous_question"] = "앞 질문"
        expected.update(scope="previous_results", sort="keep")
    if kind == "compare":
        row["compare_by"] = "무게"
        expected["references"] = [dict(by="position", position=i, name=None) for i in (1, 2)]
    return row


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.contract = Mock(categories=set(), generation_sha256="synthetic", validate=_parse)
        self.rows = [_example(k, i) for k in ("situation", "filter", "follow_up", "compare") for i in range(10)]
        self.bank = dict(schema_version="llm-questions.v1", purpose="model_selection", questions=self.rows)
        self.answers = {q["id"]: json.dumps(q["expected"]) for q in self.rows[10:]}

    def report(self):
        from ml.llm.selection import score_interpretations

        return score_interpretations(self.contract, json.dumps(self.bank),
                                     json.dumps({"demo": self.answers}))["models"]["demo"]

    def change_answer(self, index, **fields):
        row = self.rows[index]
        self.answers[row["id"]] = json.dumps(dict(row["expected"], **fields))

    def test_three_kinds_have_separate_denominators(self):
        result = self.report()
        self.assertEqual(result["total"]["matched"], 30)
        self.assertEqual(result["by_kind"]["follow_up"]["accuracy"], 1)

    def test_missing_question_blocks_comparison(self):
        self.rows.pop()
        self.answers.pop("compare-9")
        with self.assertRaises(ValueError):
            self.report()

    def test_no_single_or_repeated_reference_in_label(self):
        target = self.rows[-1]["expected"]["references"][0]
        for refs in ([target], [target, target]):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.rows[-1]["expected"]["references"] = refs
                self.report()

    def test_invalid_compare_scope_and_sort_are_rejected(self):
        for field, value in (("scope", "previous_query"), ("sort", "relevance")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.rows[-1]["expected"][field] = value
                self.report()
            self.rows[-1] = _example("compare", 9)

    def test_bad_labels_are_not_response_failures(self):
        self.contract.validate = Mock(side_effect=OutputError("invalid_json"))
        with self.assertRaises(ValueError):
            self.report()

    def test_missing_answer_blocks_comparison(self):
        self.answers.pop("filter-0")
        with self.assertRaises(ValueError):
            self.report()

    def test_attribute_order_is_irrelevant_across_names(self):
        changes = self.rows[10]["expected"]["changes"]
        self.change_answer(10, changes=changes[::-1])
        self.assertEqual(self.report()["total"]["matched"], 30)

    def test_same_condition_preserves_change_order(self):
        sequence = [_change("brand", None, "A"), _change("brand", None, "B", "add")]
        self.rows[10]["expected"]["changes"] = sequence
        self.change_answer(10, changes=sequence[::-1])
        self.assertEqual(self.report()["total"]["mismatched"], 1)

    def test_unknown_alias_blocks_final_score(self):
        changes = deepcopy(self.rows[10]["expected"]["changes"])
        changes[0]["value"] = "다른 명칭"
        self.change_answer(10, changes=changes)
        report = self.report()
        self.assertEqual(report["total"]["pending"], 1)
        self.assertIsNone(report["total"]["accuracy"])
        self.assertEqual(report["by_kind"]["compare"]["accuracy"], 1)

    def test_definite_error_overrides_unresolved_alias(self):
        changes = deepcopy(self.rows[10]["expected"]["changes"])
        changes[0]["value"] = "다른 명칭"
        changes[1]["value"] = "검정"
        self.change_answer(10, changes=changes)
        self.assertEqual(self.report()["total"]["mismatched"], 1)

    def test_reversed_references_need_a_policy(self):
        refs = self.rows[30]["expected"]["references"]
        self.change_answer(30, references=refs[::-1])
        self.assertEqual(self.report()["total"]["pending"], 1)

    def test_wrong_reference_is_not_a_direction_question(self):
        self.change_answer(30, references=self.rows[30]["expected"]["references"][:1])
        self.assertEqual(self.report()["total"]["mismatched"], 1)

    def test_failed_output_and_malformed_text_remain_in_denominator(self):
        self.answers["compare-1"] = {"failure": "timeout"}
        self.answers["follow_up-0"] = "{"
        self.assertEqual(self.report()["total"]["accuracy"], 28 / 30)

    def test_does_not_accept_repaired_objects(self):
        self.answers["compare-1"] = self.rows[-1]["expected"]
        with self.assertRaises(ValueError):
            self.report()

    def test_blank_context_is_not_allowed(self):
        self.rows[20]["previous_question"] = "  "
        with self.assertRaises(ValueError):
            self.report()
