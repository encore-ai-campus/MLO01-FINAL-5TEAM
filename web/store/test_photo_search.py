"""Acceptance tests without a model, external services or production DB."""
from unittest import TestCase


class PhotoSearchTests(TestCase):
    def test_followup_keeps_color_and_updates_won(self):
        from store.photo_filters import parse

        black = parse("검은색으로 보여줘", {})
        limited = parse("그중 10만 원 이하", black)
        self.assertEqual(limited, {"color": "검정", "high": 100000})
        self.assertEqual(parse("갈색으로", limited), {"color": "갈색", "high": 100000})
        self.assertEqual(parse("조건 초기화", limited), {})
        self.assertEqual(black, {"color": "검정"})

    def test_invalid_range_and_negation(self):
        from store.photo_filters import parse

        for value in ("15만원 이상 10만원 이하", "검정 말고", "200달러", "-10원"):
            with self.assertRaises(ValueError):
                parse(value, {})

    def test_open_price_bounds(self):
        from store.photo_filters import parse

        self.assertEqual(parse("5만원 초과 150,000원 미만", {}), {"low": 50001, "high": 149999})

    def test_photo_token_bound_to_browser(self):
        from django.core.signing import BadSignature
        from django.test import override_settings

        from store.photo_state import pack, unpack

        with override_settings(SECRET_KEY="photo-test-only"):
            token = pack("a", "[0.5]", "가방", {"high": 70000})
            self.assertEqual(unpack("a", token), ["[0.5]", "가방", {"high": 70000}])
            with self.assertRaises(BadSignature):
                unpack("b", token)

    def test_catalog_rejects_duplicate_ids_and_wrong_size(self):
        from store.photo_catalog import validate_rows

        with self.assertRaises(ValueError):
            validate_rows([])
        with self.assertRaises(ValueError):
            validate_rows([{"product_id": 11}] * 2000)
