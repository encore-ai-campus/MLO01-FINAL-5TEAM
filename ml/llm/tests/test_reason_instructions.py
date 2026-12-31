"""The serving plan must pin the guidance that is actually sent."""
import unittest
from unittest.mock import patch


class GuidanceTest(unittest.TestCase):
    def test_slot_instruction_matches_the_reason(self):
        from ml.llm import home_chat
        from ml.llm.home_reasons import ReasonPrompt

        plan = home_chat.ChatPlan("base", "test", 96, 0)
        for kind, token in [("viewed_category", "{카테고리}"), ("viewed_brand", "{브랜드}")]:
            prompt = ReasonPrompt(kind, *home_chat.REASONS[kind], ())
            system = plan._request(prompt)["messages"][0]["content"]
            self.assertIn(token, system)
            self.assertIn("한 번", system)

    def test_instruction_changes_invalidate_version(self):
        from ml.llm import home_chat

        plan = home_chat.ChatPlan("base", "test", 96, 0)
        before = plan.version
        self.assertEqual(home_chat.GUIDANCE.keys(), home_chat.REASONS.keys())
        with patch.dict(home_chat.GUIDANCE, {"co_purchase": "changed"}):
            self.assertNotEqual(before, plan.version)
