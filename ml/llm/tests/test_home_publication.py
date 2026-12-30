"""Offline checks for the publication callback and the replay release clock."""
from dataclasses import replace
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock

from ml.llm.tests import home_chat_checks


class PublicationChecks(unittest.TestCase):
    def setUp(self):
        self.chat = home_chat_checks.ChatChecks()
        self.chat.setUp()
        self.day = self.chat.day
        self.data = self.chat.data

    def run_publication(self, texts):
        from ml.llm.home_chat import make_chat_generator
        from ml.llm.home_reasons import prepare_home_reasons

        packets = [home_chat_checks.response(t, str(i)) for i, t in enumerate(texts)]
        self.chat.send.side_effect = [json.dumps(p) for p in packets]
        generate = make_chat_generator(self.day, plan=self.chat.plan, complete=self.chat.send)
        return prepare_home_reasons(self.day, self.data.rows[:len(texts)], generate=generate,
                                    sources=self.chat.sources)

    def test_only_approved_template_is_kept_without_a_second_generation(self):
        accepted = self.data.good[0]
        result = self.run_publication([accepted, accepted])
        self.assertEqual([s.text for s in result.approved], [accepted])
        self.assertEqual(result.metrics()["rejected"], 1)
        self.assertEqual(self.chat.send.call_count, 2)

    def test_a_callback_cannot_be_created_for_another_generation_version(self):
        from ml.llm.home_chat import make_chat_generator

        with self.assertRaises(ValueError):
            make_chat_generator(replace(self.day, generation_version="other"),
                                plan=self.chat.plan, complete=self.chat.send)
        self.chat.send.assert_not_called()

    def test_bad_prompt_never_reaches_transport(self):
        from ml.llm.home_chat import make_chat_generator
        from ml.llm.home_reasons import ReasonPrompt
        from libs.llm.reason_check import REASONS

        generate = make_chat_generator(self.day, plan=self.chat.plan, complete=self.chat.send)
        brand = ReasonPrompt("viewed_brand", *REASONS["viewed_brand"], ())
        price = ReasonPrompt("price_drop", *REASONS["price_drop"], ("10원",))
        for prompt in ({"user_id": "not-allowed"}, replace(brand, extras=("other",)),
                       replace(brand, numbers=("1%",)), replace(price, numbers=("10원 extra",))):
            with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                generate(prompt)
        self.chat.send.assert_not_called()

    def test_one_response_id_set_per_batch(self):
        from ml.llm.home_chat import make_chat_generator
        from ml.llm.home_reasons import prepare_home_reasons

        send = Mock(return_value=json.dumps(home_chat_checks.response(self.data.good[0])))
        for size in (1, 2):
            generate = make_chat_generator(self.day, plan=self.chat.plan, complete=send)
            if size == 1:
                prepare_home_reasons(self.day, self.data.rows[:size], generate=generate, sources=self.chat.sources)
            else:
                with self.assertRaises(ValueError):
                    prepare_home_reasons(self.day, self.data.rows[:size], generate=generate, sources=self.chat.sources)


class ReplayClockChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.daily_reasons import Day, Sentence
        from ml.llm.daily_verification import HomeRead
        from ml.llm.tests.test_daily_reasons import DAY, WALL

        day = Day("run", "generation", "source", DAY)
        self.new = Sentence(day, "11", "viewed_brand", "자주 보신 {브랜드} 상품이에요")
        self.old = replace(self.new, day=replace(day, cutoff_utc=DAY - timedelta(days=1)))
        self.release = DAY + timedelta(minutes=5)
        self.read = HomeRead("run", "11", "viewed_brand", self.release, WALL)
        self.rows = [(self.new, self.release), (self.old, DAY)]

    def test_equal_release_uses_previous_even_when_wall_clock_is_later(self):
        from ml.llm.daily_verification import verify_replay_selection

        verify_replay_selection(self.rows, self.read, self.old)
        with self.assertRaises(ValueError):
            verify_replay_selection(self.rows, self.read, self.new)

    def test_exact_release_without_previous_uses_fixed_reason(self):
        from ml.llm.daily_verification import verify_replay_selection

        verify_replay_selection(self.rows[:1], self.read, None)

    def test_strictly_after_release_then_rewind(self):
        from ml.llm.daily_verification import verify_replay_selection

        step = timedelta(microseconds=1)
        verify_replay_selection(self.rows, replace(self.read, replay_at=self.release + step), self.new)
        verify_replay_selection(self.rows, replace(self.read, replay_at=self.release - step), self.old)

    def test_invalid_release_before_cutoff_is_not_eligible(self):
        from ml.llm.daily_verification import verify_replay_selection

        early = self.new.day.cutoff_utc - timedelta(seconds=1)
        verify_replay_selection([(self.new, early), self.rows[1]], self.read, self.old)

    def test_wrong_run_and_item_are_not_eligible(self):
        from ml.llm.daily_verification import verify_replay_selection

        for change in (dict(replay_run_id="other"), dict(product_id="12"), dict(kind="price_drop")):
            verify_replay_selection(self.rows, replace(self.read, **change), None)

    def test_naive_time_and_ambiguous_edition_are_rejected(self):
        from ml.llm.daily_verification import verify_replay_selection

        with self.assertRaises(ValueError):
            verify_replay_selection([(self.new, self.release.replace(tzinfo=None))], self.read, None)
        with self.assertRaises(ValueError):
            verify_replay_selection(self.rows + [self.rows[1]], self.read, self.old)
