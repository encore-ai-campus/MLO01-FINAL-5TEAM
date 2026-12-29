"""Synthetic OpenAI-compatible messages with the actual shared checker. No model or network."""
from dataclasses import replace
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock

from ml.llm.tests import home_reason_checks


def response(text, key="one", **changes):
    message = dict(role="assistant", content=text)
    choice = dict(index=0, message=message, finish_reason="stop")
    return dict(id=key, object="chat.completion", model="base", choices=[choice]) | changes


class ChatChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.home_chat import ChatPlan, prepare_chat_reasons
        from ml.llm.home_reasons import DailySources

        self.run_chat = prepare_chat_reasons
        self.data = home_reason_checks.HomeChecks()
        self.data.setUp()
        self.plan = ChatPlan("base", "pinned-deployment", 48, 0)
        self.day = replace(self.data.day, generation_version=self.plan.version)
        self.data.limit = replace(self.data.limit, day=self.day)
        self.sources = DailySources(**self.data.opts)
        self.send = Mock()

    def execute(self, rows=None, day=None):
        return self.run_chat(day or self.day, rows if rows is not None else self.data.rows,
                             plan=self.plan, sources=self.sources, complete=self.send)

    def test_six_reasons_to_verified_storage_and_rewind(self):
        from ml.llm.daily_verification import HomeRead, verify_saved, verify_selection

        self.send.side_effect = [json.dumps(response(text, str(i))) for i, text in enumerate(self.data.good)]
        result = self.execute()
        self.assertEqual([s.text for s in result.approved], self.data.good)
        verify_saved(result, reversed(result.approved))
        self.assertEqual(self.data.lookup.call_count, 1)
        stamp = self.day.cutoff_utc
        later = stamp + timedelta(seconds=1)
        row = result.approved[0]
        receipts = [(row, later)]
        read = HomeRead("test", row.product_id, row.kind, later, later)
        verify_selection(receipts, read, row)
        verify_selection(receipts, replace(read, replay_at=stamp), None)
        verify_selection(receipts, replace(read, observed_at=stamp), None)

    def test_private_values_and_other_numbers_are_absent(self):
        from libs.llm.reason_check import REASONS

        self.send.side_effect = [json.dumps(response("", str(i))) for i in range(6)]
        result = self.execute()
        self.assertEqual(result.metrics()["rejection_counts"], {"empty": 6})
        for call, (kind, _) in zip(self.send.call_args_list, self.data.rows, strict=True):
            request, = call.args
            self.assertEqual(set(request), {"model", "messages", "temperature", "max_tokens", "stream", "n",
                                            "chat_template_kwargs"})
            self.assertEqual(request["model"], "base")
            self.assertEqual(request["chat_template_kwargs"], {"enable_thinking": False})
            messages = request["messages"]
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertNotIn("sample", str(messages))
            claims, extras = REASONS[kind]
            numbers = {"price_drop": ["10원"], "view_to_purchase": ["12%"]}.get(kind, [])
            self.assertEqual(json.loads(messages[1]["content"]),
                             dict(kind=kind, claims=list(claims), extras=list(extras), numbers=numbers))

    def test_unverified_text_never_reaches_storage(self):
        from ml.llm.daily_verification import verify_saved

        texts = [self.data.good[0], "가격이 10원으로 내려갔어요"]
        self.send.side_effect = [json.dumps(response(t, str(i))) for i, t in enumerate(texts)]
        result = self.execute([self.data.rows[0], self.data.rows[-1]])
        self.assertEqual(result.metrics()["rejection_counts"], {"misused_number": 1})
        self.assertEqual(result.pass_rate, 0.5)
        self.assertEqual([s.text for s in result.approved], texts[:1])
        with self.assertRaises(ValueError):
            verify_saved(result, result.approved * 2)

    def test_bad_last_input_prevents_all_calls(self):
        self.data.stats["source_version"] = "wrong"
        with self.assertRaises(ValueError):
            self.execute()
        self.send.assert_not_called()

    def test_version_mismatch_stops_before_generation(self):
        for changes in (dict(model="other"), dict(deployment="other"), dict(max_tokens=30), dict(temperature=1)):
            day = replace(self.day, generation_version=replace(self.plan, **changes).version)
            with self.assertRaises(ValueError):
                self.execute(day=day)
        self.send.assert_not_called()

    def test_duplicate_response_identifier_stops_batch(self):
        self.send.return_value = json.dumps(response(self.data.good[0]))
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.send.call_count, 2)

    def test_reject_unfinished_refused_or_nonassistant_content(self):
        item = response(self.data.good[0])["choices"][0]
        for patch in (dict(finish_reason="length"), dict(index=True), dict(message=None),
                      *(dict(message=item["message"] | bad) for bad in [
                          dict(refusal="no"), dict(role="user"), dict(tool_calls=[{}]), dict(content=None),
                          dict(function_call={"name": "example"})])):
            self.send.return_value = json.dumps(response("ignored", choices=[item | patch]))
            with self.assertRaises(ValueError):
                self.execute(self.data.rows[:1])

    def test_malformed_response_fails_closed(self):
        raw = response(self.data.good[0])
        for patch in (dict(model="wrong"), dict(id=""), dict(error={}), dict(choices=[]),
                      dict(object="chat.completion.chunk"), dict(choices=raw["choices"] * 2)):
            self.send.return_value = json.dumps(raw | patch)
            with self.assertRaises(ValueError):
                self.execute(self.data.rows[:1])
        self.send.return_value = '{"model":"base",' + json.dumps(raw)[1:]
        with self.assertRaises(ValueError):
            self.execute(self.data.rows[:1])

    def test_no_retry_after_timeout(self):
        self.send.side_effect = [json.dumps(response(self.data.good[0])), TimeoutError()]
        with self.assertRaises(TimeoutError):
            self.execute()
        self.assertEqual(self.send.call_count, 2)

    def test_no_generation_for_empty_input(self):
        result = self.execute([])
        self.send.assert_not_called()
        self.assertIsNone(result.pass_rate)

    def test_invalid_config_is_not_sent(self):
        for changes in (dict(max_tokens=True), dict(max_tokens=0), dict(model=" "), dict(deployment=""),
                        dict(temperature=True), dict(temperature=float("nan")), dict(temperature=-1)):
            with self.assertRaises(ValueError):
                replace(self.plan, **changes)
        self.send.assert_not_called()
