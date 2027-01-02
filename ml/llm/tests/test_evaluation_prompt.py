"""Offline examples for interpretation. No provider, data installation or schema library."""
from copy import deepcopy
import json
import unittest


def request(method="base", kind="interpretation", question="첫 질문"):
    from ml.llm.evaluation_prompt import evaluation_messages

    turns = [{"role": "system", "content": "catalog"},
             {"role": "user", "content": json.dumps({"question": question}, ensure_ascii=False)}]
    original = deepcopy(turns)
    result = evaluation_messages(method, kind, turns)
    if turns != original:
        raise AssertionError("Changed source messages")
    return original, result


class EvaluationPromptTest(unittest.TestCase):
    def test_examples_precede_the_unmodified_current_turn(self):
        original, turns = request()
        self.assertEqual([turns[0], turns[-1]], original)
        self.assertEqual([t["role"] for t in turns[1:-1]], ["user", "assistant"] * 4)
        labels = [json.loads(t["content"]) for t in turns[2:-1:2]]
        self.assertEqual([x["intent"] for x in labels], ["situation", "filter", "follow_up", "compare"])

    def test_fixed_examples_even_when_model_and_question_change(self):
        self.assertEqual(request()[1][1:-1], request("lora", question="다른 질문")[1][1:-1])

    def test_no_examples_for_other_routes(self):
        for method, kind in [(None, "interpretation"), ("rule", "interpretation"),
                             ("base", "explanation"), ("lora", "explanation"), (None, "explanation")]:
            original, turns = request(method, kind)
            self.assertEqual(turns, original)

    def test_context_turns_have_the_previous_question_only_when_needed(self):
        _, turns = request()
        inputs = [json.loads(t["content"]) for t in turns[1:-1:2]]
        self.assertEqual([set(row) for row in inputs], [{"question"}] * 2 +
                         [{"question", "previous_question"}] * 2)
        self.assertEqual(len({s for row in inputs for s in row.values()}), 6)

    def test_reject_duplicate_insertion(self):
        _, turns = request()
        from ml.llm.evaluation_prompt import evaluation_messages

        with self.assertRaises(ValueError):
            evaluation_messages("base", "interpretation", turns)

    def test_reject_answer_fields_inside_user_input(self):
        original, _ = request()
        from ml.llm.evaluation_prompt import evaluation_messages

        original[-1]["content"] = '{"question":"query","expected":{}}'
        with self.assertRaises(ValueError):
            evaluation_messages("lora", "interpretation", original)

    def test_overlap_check_includes_previous_turns_and_normalizes_spacing(self):
        _, turns = request()
        from ml.llm.evaluation_prompt import check_disjoint

        history = json.loads(turns[-3]["content"])["previous_question"]
        with self.assertRaises(ValueError):
            check_disjoint([{"question": "별개", "previous_question": " ".join(history) + "!"}])
