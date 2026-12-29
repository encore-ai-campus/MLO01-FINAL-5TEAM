"""319번 원본 통합 검수. 공용 형식과 PM 확정 파일을 명시적으로 대조한다."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator


def example(**changes):
    obj = dict(schema_version="interpretation.v1", intent="situation", scope="catalog",
               categories=["sport.diving"], changes=[], references=[], sort="relevance")
    obj.update(changes)
    return obj


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class GenerationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ml.llm.generation import DEFAULT_SCHEMA_PATH, Interpretation, OutputError

        cls.schema = Path(os.environ.get("ML_INTERPRETATION_SCHEMA", DEFAULT_SCHEMA_PATH))
        catalog = os.environ.get("ML_CATEGORY_GROUPS")
        if not catalog:
            raise ValueError("ML_CATEGORY_GROUPS must point to the confirmed category_groups.csv")
        cls.catalog = Path(catalog)
        cls.contract = Interpretation(cls.schema, cls.catalog)
        cls.error = OutputError
        cls.grammar = Draft202012Validator(cls.contract.structured_outputs()["json"])

    def test_checkout_inputs_and_selection_hash(self):
        from ml.llm.comparison import BANK, BANK_SHA256, prepare_inputs

        lf = BANK.read_bytes().replace(b"\r\n", b"\n").decode()
        result = prepare_inputs(self.contract, lf)
        self.assertEqual(result["selection_sha256"], BANK_SHA256)
        self.assertEqual(len(result["inputs"]), 40)
        self.assertEqual(prepare_inputs(self.contract, lf.replace("\n", "\r\n")), result)

    def reject(self, text, expected):
        with self.assertRaises(self.error) as rejected:
            self.contract.validate(text)
        self.assertEqual(rejected.exception.reason, expected)
        return rejected.exception

    def test_schema_bytes_are_pinned_before_parsing(self):
        with self.assertRaisesRegex(ValueError, "schema_sha256"):
            type(self.contract)(self.catalog, self.catalog)

    def test_catalog_bytes_are_pinned_before_parsing(self):
        with self.assertRaisesRegex(ValueError, "catalog_sha256"):
            type(self.contract)(self.schema, self.schema)

    def test_new_bytes_on_disk_require_reloading(self):
        with patch.object(Path, "read_bytes", return_value=self.schema.read_bytes() + b"\n"):
            with self.assertRaisesRegex(ValueError, "schema_sha256"):
                type(self.contract)(self.schema, self.catalog)

    def test_mutating_request_cannot_affect_later_calls(self):
        request = self.contract.structured_outputs()
        request["json"].clear()
        self.assertTrue(self.contract.structured_outputs()["json"])

    def test_catalog_contains_all_confirmed_keys(self):
        self.assertEqual(len(self.contract.categories), 270)
        self.assertIn("sport.diving", self.contract.categories)

    def test_accepted_doc_remains_unchanged(self):
        doc = example(sort="sales_desc")
        self.assertEqual(self.contract.validate(encode(doc)), doc)

    def test_duplicate_array_is_rejected_without_repair(self):
        obj = example(categories=["sport.diving", "sport.diving"])
        error = self.reject(encode(obj), "schema.uniqueItems")
        self.assertEqual(error.path, "$.categories")

    def test_no_new_field_even_when_it_is_null(self):
        self.reject(encode(example(extra_field=None)), "schema.additionalProperties")

    def test_unlisted_category_rejected_at_both_stages(self):
        obj = example(categories=["unknown"])
        self.assertFalse(self.grammar.is_valid(obj))
        self.assertEqual(self.reject(encode(obj), "unknown_category").path, "$.categories[0]")

    def test_reject_duplicate_even_if_it_is_escaped(self):
        text = r'{"\u0073ort":"sales_desc",' + encode(example())[1:]
        self.reject(text, "duplicate_key")

    def test_reject_duplicate_nested_keys(self):
        self.reject('{"changes":[{"value":"a","value":"b"}]}', "duplicate_key")

    def test_reject_non_json_numbers_and_overflow(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.subTest(number=number):
                self.reject('{"changes":[' + number + ']}', "nonfinite_number")

    def test_lossy_fraction_cannot_turn_into_a_position(self):
        obj = example(intent="compare", categories=[],
                      references=[dict(by="position", position=1, name=None)])
        self.reject(encode(obj).replace(":1,", ":1.0000000000000001,"), "invalid_number")

    def test_reject_lone_surrogate_inside_model_string(self):
        self.reject(r'{"sort":"\ud800"}', "invalid_unicode")

    def test_reject_incomplete_wrapped_or_trailing_text(self):
        raw = encode(example())
        for value in (raw[:-1], raw + "끝", raw + raw, "~~~json\n" + raw + "\n~~~"):
            with self.subTest(value=value):
                self.reject(value, "invalid_json")

    def test_preparsed_input_cannot_bypass_duplicate_check(self):
        self.reject(example(), "raw_text_required")

    def test_error_string_excludes_model_output(self):
        err = self.reject(encode(example(sort="PrivateValue")), "schema.enum")
        self.assertNotIn("PrivateValue", str(err))

    def test_invalid_filter_scope_rejected_during_generation(self):
        obj = example(intent="filter", scope="previous_query", categories=[])
        self.assertFalse(self.grammar.is_valid(obj))

    def test_sales_sort_only_kept_for_followup_or_previous_comparison(self):
        self.assertFalse(self.grammar.is_valid(example(sort="keep")))
        obj = example(intent="follow_up", categories=[], sort="keep", scope="previous_query")
        self.assertTrue(self.grammar.is_valid(obj))

    def test_relative_price_requires_exactly_one_reference(self):
        price = dict(field="price", name=None, action="set", operator="lower_than_reference",
                     value=None, upper=None, unit=None)
        refs = [dict(by="recent_viewed", position=None, name=None),
                dict(by="position", position=2, name=None)]
        for size in (0, 1, 2):
            with self.subTest(size=size):
                obj = example(intent="filter", categories=[], changes=[price], references=refs[:size])
                self.assertEqual(self.grammar.is_valid(obj), size == 1)

    def test_non_numeric_attribute_must_not_become_a_boundary(self):
        change = dict(field="attribute", name="무게", action="set", operator="lte",
                      value="가벼운", upper=None, unit=None)
        obj = example(intent="filter", categories=[], changes=[change])
        self.assertFalse(self.grammar.is_valid(obj))
        self.reject(encode(obj), "schema.pattern")

    def test_compound_reference_and_unit_condition_stays_possible(self):
        obj = example(intent="filter", categories=[],
                      changes=[dict(field="attribute", name="무게", action="set",
                                    operator="lte", value="1.2", upper=None, unit="kg"),
                               dict(field="price", name=None, action="set",
                                    operator="lower_than_reference", value=None, upper=None, unit=None)],
                      references=[dict(by="recent_viewed", position=None, name=None)])
        self.assertTrue(self.grammar.is_valid(obj))
        self.assertEqual(self.contract.validate(encode(obj)), obj)
