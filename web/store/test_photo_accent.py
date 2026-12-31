from importlib.util import find_spec
from unittest import TestCase, skipUnless

from store.photo_filters import parse


class AccentSearchTests(TestCase):
    def test_explicit_roles(self):
        for q in ("검정 바탕에 파란 포인트", "주색 검정 보조색 파랑", "보조색 파랑 주색 검정",
                  "파란 포인트가 있는 검정 가방"):
            self.assertEqual(parse(q, {}), {"color": "검정", "accent": "파랑"})

    def test_continuation(self):
        previous = {"color": "검정", "high": 100000}
        both = parse("파란 포인트만", previous)
        self.assertEqual(both, dict(previous, accent="파랑"))
        self.assertEqual(parse("보조색 해제", both), previous)
        self.assertEqual(parse("주색 해제", both), {"high": 100000, "accent": "파랑"})
        self.assertEqual(parse("색상 해제", both), {"high": 100000})
        self.assertEqual(parse("보조색을 빨강으로", both), dict(previous, accent="빨강"))

    def test_reject_ambiguous_or_repeated(self):
        for text in ("검정이랑 파랑", "검정 바탕에 검은 포인트", "검정 바탕에 파랑 빨강 배색"):
            with self.assertRaises(ValueError):
                parse(text, {})

    @skipUnless(find_spec("numpy") and find_spec("PIL"), "Optional vision dependencies")
    def test_solid_area_not_trim(self):
        import numpy as np
        from PIL import Image
        from store.photo_accent import secondary

        pixels = np.full((40, 40, 3), 40, dtype=np.uint8)
        mask = np.ones((40, 40), dtype=bool)
        pixels[:2] = [55, 75, 150]
        self.assertIsNone(secondary(Image.fromarray(pixels), mask, "검정"))
        pixels[:12] = [55, 75, 150]
        self.assertEqual(secondary(Image.fromarray(pixels), mask, "검정"), "파랑")
        mask[:12] = False
        self.assertIsNone(secondary(Image.fromarray(pixels), mask, "검정"))
