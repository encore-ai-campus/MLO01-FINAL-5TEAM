"""Integration with the pinned category CSV, shared schema and held-out bank."""
import json
import os
import unittest

from ml.llm.comparison import _inputs
from ml.llm.evaluation_prompt import check_disjoint, evaluation_messages
from ml.llm.final_audit import FINAL, read_questions
from ml.llm.generation import Interpretation


class EvaluationPromptContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = Interpretation(catalog_path=os.environ["ML_CATEGORY_GROUPS"])
        cls.inputs = _inputs(read_questions(cls.contract, FINAL.read_bytes()))

    def test_no_example_question_or_history_in_the_final_bank(self):
        rows = [entry["content"] for entry in self.inputs.values()]
        self.assertEqual(len(rows), 80)
        self.assertEqual(sum("previous_question" in row for row in rows), 40)
        check_disjoint(rows)

    def test_examples_match_the_interpretation_contract_and_meaning(self):
        sample = [{"role": "system", "content": "test"}, {"role": "user", "content": '{"question":"test"}'}]
        prompts = evaluation_messages("base", "interpretation", sample)
        situation, search, follow, compare = [self.contract.validate(m["content"]) for m in prompts[2:-1:2]]
        self.assertEqual(situation["categories"], ["낚시 장비"])
        self.assertEqual((search["changes"][0]["value"], search["sort"]), ("키보드", "sales_desc"))
        self.assertEqual((follow["scope"], follow["changes"][0]["action"], follow["sort"]),
                         ("previous_query", "clear", "keep"))
        self.assertEqual(compare["scope"], "previous_results")
        self.assertEqual([r["position"] for r in compare["references"]], [4, 7])

    def test_identical_prefix_for_all_methods_and_questions_preserves_the_input(self):
        prefix = None
        for row in self.inputs.values():
            question = json.dumps(row["content"], ensure_ascii=False)
            messages = [{"role": "system", "content": "test"}, {"role": "user", "content": question}]
            for method in ("base", "lora"):
                turns = evaluation_messages(method, "interpretation", messages)
                if prefix is None:
                    prefix = turns[:-1]
                self.assertEqual(turns[:-1], prefix)
                self.assertEqual(turns[-1]["content"], question)
