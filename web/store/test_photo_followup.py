from unittest import TestCase

from store.photo_filters import parse


class PhotoFollowupTests(TestCase):
    def test_narrow_then_change_color(self):
        black = parse("여기서 검은색만", {})
        budget = parse("그중에 10만원 이하로 보여줘", black)
        self.assertEqual(budget, {"color": "검정", "high": 100000})
        self.assertEqual(parse("검정 말고 갈색으로", budget),
                         {"color": "갈색", "high": 100000})
        self.assertEqual(black, {"color": "검정"})

    def test_remove_one_condition(self):
        both = {"low": 30000, "high": 100000, "color": "검정"}
        self.assertEqual(parse("가격 제한만 풀어 줘", both), {"color": "검정"})
        self.assertEqual(parse("색상만 빼 줘", both), {"low": 30000, "high": 100000})

    def test_invalid_change_is_not_a_reset(self):
        prior = {"color": "검정", "high": 100000}
        for question in ("검정 말고", "갈색 말고 흰색", "20만원 이상"):
            with self.assertRaises(ValueError):
                parse(question, prior)
        self.assertEqual(prior, {"color": "검정", "high": 100000})
