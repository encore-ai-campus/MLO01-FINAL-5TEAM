"""Dark shades in the photo catalog and follow-up filters."""
import unittest
from importlib.util import find_spec

from store.photo_filters import parse
from store.photo_shade import dark_green


class ShadeTests(unittest.TestCase):
    def test_refine_by_shade(self):
        for term in ("짙은 녹색", "다크 그린", "진한 초록색", "dark green", "진녹색"):
            self.assertEqual(parse(term, {"high": 100000}),
                             {"color": "짙은 녹색", "high": 100000})
        self.assertEqual(parse("녹색", {}), {"color": "초록"})

    def test_switch_to_black(self):
        result = parse("짙은 녹색 말고 검정", {"color": "짙은 녹색"})
        self.assertEqual(result, {"color": "검정"})

    @unittest.skipUnless(find_spec("numpy"), "Optional vision dependencies")
    def test_green_body_with_black_straps(self):
        import numpy as np

        self.assertTrue(dark_green(np.array([[47, 57, 47]] * 65 + [[20, 20, 20]] * 35)))

    @unittest.skipUnless(find_spec("numpy"), "Optional vision dependencies")
    def test_neutral_cast_navy_and_small_green_details(self):
        import numpy as np

        for rgb in ([43, 43, 43], [38, 42, 39], [32, 40, 58], [71, 59, 47]):
            self.assertFalse(dark_green(np.array([rgb] * 90 + [[40, 72, 44]] * 10)))
