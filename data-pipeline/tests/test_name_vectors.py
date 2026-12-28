import unittest


class NameVectorTests(unittest.TestCase):
    def test_numeric_keys_keep_original_vocabulary_and_order(self):
        from data08.name_vectors import names
        old = names([], [], [], [("소재", "면")])
        new = names([], [], [], [("소재", "면")], [("무게",), ("무게",), ("용량",)])
        self.assertEqual(new[:len(old)], old)
        self.assertEqual([r[:2] for r in new[len(old):]],
                         [("value", "numeric:무게"), ("value", "numeric:용량")])

    def test_keys_remain_distinct(self):
        from data08.name_vectors import names
        rows = names([("얼굴",)], [("x", "얼굴")], [("  ",), ("Abc",), (r"\N",)], [("소재", "면"), ("겉감", "면")])
        self.assertEqual(len(rows), 5)
        self.assertIn(("category", "x", "얼굴"), rows)

    def test_no_cross_kind(self):
        from data08.name_vectors import indices
        rows = [("category", "apple", "apple"), ("brand", "apple", "apple")]
        self.assertEqual(indices(rows, "brand"), [1])

    def test_model_revision_and_dimensions(self):
        from data08.load_name_vectors import version
        info = dict(model="bge-m3", revision="a" * 40, dim=1024)
        self.assertEqual(version(info), "bge-m3@" + "a" * 40 + "-int8-v1")
        for change in (dict(dim=384), dict(revision="unknown"), dict(model="invalid")):
            with self.assertRaises(ValueError):
                version(info | change)
