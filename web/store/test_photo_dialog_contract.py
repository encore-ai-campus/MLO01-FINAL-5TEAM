"""Keep distinct color roles when refining the same photo."""
from unittest import TestCase

from store.photo_filters import parse


class PhotoDialogContractTests(TestCase):
    def test_accent_preserves_budget_and_primary(self):
        previous = {"color": "검정", "high": 100000}
        self.assertEqual(parse("파란 포인트만", previous), dict(previous, accent="파랑"))

    def test_clear_only_accent(self):
        selected = {"color": "검정", "accent": "파랑", "high": 100000}
        self.assertEqual(parse("보조색 해제", selected), {"color": "검정", "high": 100000})

    def test_request_dark_green(self):
        self.assertEqual(parse("짙은 녹색으로", {}), {"color": "짙은 녹색"})
