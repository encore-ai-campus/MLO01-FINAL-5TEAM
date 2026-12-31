"""The experiment only changes examples and the system instruction."""
import json
from pathlib import Path
import unittest


class FocusedPromptTests(unittest.TestCase):
    def test_direct_instruction_follows_each_question_and_preserves_assistant_turns(self):
        from ml.llm.focused_prompt import direct_turn

        answer = {"role": "assistant", "content": "answer"}
        self.assertEqual(direct_turn(answer), answer)
        user = {"role": "user", "content": json.dumps({"question": "긴 질문"})}
        text = direct_turn(user)["content"]
        self.assertLess(text.index("긴 질문"), text.index("최소한의 필수품"))
        self.assertEqual(json.loads(user["content"]), {"question": "긴 질문"})

    def test_extra_examples_are_reviewed_training_variants(self):
        from ml.llm.focused_prompt import EXTRA

        path = Path(__file__).resolve().parents[3] / "verification/llm-questions/training.json"
        rows = {row["id"]: row for row in json.loads(path.read_bytes())["questions"]}
        for key, number, text, target in EXTRA:
            row = rows[key]
            self.assertIn(number, row["checked_paraphrases"])
            self.assertEqual(text, row["paraphrases"][number - 1])
            self.assertEqual([target], row["expected"]["categories"])

    def test_bad_catalog_does_not_reach_generation(self):
        from ml.llm.focused_prompt import focused_messages

        with self.assertRaises(ValueError):
            focused_messages(b"invalid catalog", "추천")

    def test_empty_and_multiple_needs_remain_supported(self):
        from ml.llm.focused_prompt import FOCUS

        self.assertIn("빈 배열", FOCUS)
        self.assertIn("서로 다른", FOCUS)
