import unittest


class AttributeTest(unittest.TestCase):
    def test_summary_counts(self):
        from data08.load_attributes import validate_summary

        validate_summary({"생성한 상품": 200458, "속성 행 수": 1068824})

    def test_wrong_summary_stops_import(self):
        from data08.load_attributes import validate_summary

        with self.assertRaises(ValueError):
            validate_summary({"생성한 상품": 200458, "속성 행 수": 1068823})

    def test_missing_values_are_not_zero(self):
        from data08.load_attributes import encode

        self.assertEqual(encode([None, 0, "", "무게"]), '\\N,0,,무게\n')
