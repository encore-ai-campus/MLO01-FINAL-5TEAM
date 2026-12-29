import unittest

from chat_turn import Conversation


def change(field, value, op="eq", name=None):
    return dict(field=field, action="clear" if value is None else "set", operator=op,
                value=value, name=name, upper=None, unit=None)


def turn(*changes, scope="previous_query", sort="keep"):
    return dict(schema_version="interpretation.v1", scope=scope, categories=[], references=[],
                changes=list(changes), sort=sort, intent="filter" if scope == "catalog" else "follow_up")


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.chat = Conversation()
        self.chat.apply("삼성 100 이하 싼 순", turn(change("brand", "삼성"), change("price", "100", "lte"),
                                                scope="catalog", sort="price_asc"))
        self.chat.record_display([42, 55])

    def test_follow_up(self):
        state = self.chat.apply("삼성 말고 LG로", turn(change("brand", "LG")))
        self.assertEqual([c[3] for c in state.conditions], ["100", "LG"])
        state = self.chat.apply("가격은 상관없어", turn(change("price", None, None)))
        self.assertEqual([c[3] for c in state.conditions], ["LG"])
        self.assertEqual(state.sort, "price_asc")

    def test_previous_only(self):
        state = self.chat.apply("그중에 싼 순", turn(scope="previous_results", sort="price_asc"))
        self.assertEqual(state.restrict_to, (42, 55))
        self.assertEqual(state.displayed, ())

    def test_end(self):
        self.chat.end()
        with self.assertRaises(ValueError):
            self.chat.apply("그중에", turn(scope="previous_results"))

    def test_bad_attribute_does_not_change_search(self):
        before = self.chat.search
        bad = turn(change("attribute", "예", name="세탁 가능"), scope="catalog", sort="relevance")
        with self.assertRaisesRegex(ValueError, "속성"):
            self.chat.apply("물에 강한 운동화", bad, (["세탁 가능=예"], ["세탁 가능=예"]))
        self.assertEqual(before, self.chat.search)
        state = self.chat.apply("물에 강한 운동화", bad, (["세탁 가능=예"], ["세탁 가능=예", "방수=예"]))
        self.assertEqual(state.conditions, (("attribute", "방수", "eq", "예", None, None),))
