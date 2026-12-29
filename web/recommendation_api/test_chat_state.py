import unittest
from decimal import Decimal

from chat_state import fingerprint, pack, restore
from chat_turn import Conversation, Search


class SharedChatTests(unittest.TestCase):
    def setUp(self):
        self.key = fingerprint("login", "session", "login-id")
        chat = Conversation()
        chat.search = Search((("price", None, "lte", "180", None, None),),
                             "price_asc", ("5", "2"), ("2", "5"), ("스마트폰",))
        chat.shown = [{"id": "2", "amount": Decimal("100.10")},
                      {"id": "5", "amount": Decimal("130.30")}]
        chat.history = {"events": ["sensitive-event"]}
        self.value = pack(chat, self.key)

    def test_prices_and_result_order_round_trip(self):
        fresh = restore(self.value, self.key, None)
        self.assertEqual(fresh._base("previous_results").restrict_to, ("2", "5"))
        self.assertEqual(fresh.shown[0]["amount"], Decimal("100.10"))
        self.assertEqual(fresh.search.groups, ("스마트폰",))
        self.assertEqual(fresh.search.conditions[0][3], "180")

    def test_new_scope_has_no_previous_results(self):
        other = restore(self.value, fingerprint("other"), None)
        self.assertIsNone(other.search)
        self.assertEqual(other.shown, [])

    def test_history_and_identity_are_not_serialized(self):
        self.assertNotIn("sensitive-event", self.value)
        self.assertNotIn("login-id", self.value)

    def test_empty_value_clears_context(self):
        self.assertIsNone(restore("", self.key, None).search)
