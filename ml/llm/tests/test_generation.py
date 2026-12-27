"""319번 오프라인 단위 시험. 공용 형식, 분류표, jsonschema 설치가 필요 없다."""
import unittest
from pathlib import Path

from ml.llm.generation import DEFAULT_SCHEMA_PATH, Interpretation, OutputError, _parse
from ml.llm.projection import _reference_branches


class ParseTest(unittest.TestCase):
    def reject(self, raw, reason):
        with self.assertRaises(OutputError) as exc:
            _parse(raw)
        self.assertEqual(exc.exception.reason, reason)
        self.assertEqual(exc.exception.path, "$")

    def test_json_whitespace_and_string_contents_are_preserved(self):
        self.assertEqual(_parse(' \n{"name":" 새 상품\\n "}\t'), {"name": " 새 상품\n "})

    def test_escaped_duplicate_key_is_rejected(self):
        self.reject(r'{"sort":"keep","\u0073ort":"sales_desc"}', "duplicate_key")

    def test_duplicate_nested_keys_are_rejected(self):
        self.reject('{"changes":[{"unit":null,"unit":"kg"}]}', "duplicate_key")

    def test_non_json_numbers_and_overflow_are_rejected(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.subTest(number=number):
                self.reject('{"position":' + number + "}", "nonfinite_number")

    def test_fractional_positions_cannot_be_rounded(self):
        for token in ("1.0000000000000001", "1e-999"):
            with self.subTest(token=token):
                self.reject('{"position":' + token + "}", "invalid_number")

    def test_lossless_integer_notation_is_accepted(self):
        self.assertEqual(_parse('{"position":1.0}')["position"], 1)

    def test_lone_surrogate_is_rejected(self):
        self.reject(r'{"name":"\ud800"}', "invalid_unicode")

    def test_valid_surrogate_pair_is_accepted(self):
        self.assertEqual(_parse(r'{"name":"\ud83d\udecd"}'), {"name": "🛍"})

    def test_extra_or_truncated_text_is_rejected(self):
        for raw in ('{"name":', "{}{}", "{}끝", "~~~json\n{}\n~~~"):
            with self.subTest(raw=raw):
                self.reject(raw, "invalid_json")

    def test_object_cannot_replace_raw_content(self):
        self.reject({"sort": "keep"}, "raw_text_required")

    def test_error_message_contains_no_model_text(self):
        with self.assertRaises(OutputError) as exc:
            _parse('{"user_data":"sensitive","user_data":null}')
        self.assertNotIn("sensitive", str(exc.exception))
        self.assertNotIn("user_data", str(exc.exception))


class SourceTest(unittest.TestCase):
    def test_missing_validator_is_setup_failure(self):
        import io
        from contextlib import redirect_stderr
        from unittest.mock import patch

        from ml.llm import __main__ as cli

        for action in ("request", "validate"):
            error = ModuleNotFoundError(name="jsonschema")
            output = io.StringIO()
            with (
                self.subTest(action=action),
                patch("sys.argv", ["ml.llm", action, "groups.csv"]),
                patch.object(cli, "Interpretation", side_effect=error),
                redirect_stderr(output),
                self.assertRaises(SystemExit) as stop,
            ):
                cli.main()
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("jsonschema", output.getvalue())

    def test_default_schema_is_relative_to_this_repository(self):
        repo = Path(__file__).resolve().parents[3]
        self.assertEqual(DEFAULT_SCHEMA_PATH, repo / "libs/llm/interpretation.schema.json")

    def test_no_implicit_category_table(self):
        with self.assertRaisesRegex(ValueError, "catalog_path"):
            Interpretation()

    def test_unrelated_file_is_rejected_before_schema_parsing(self):
        with self.assertRaisesRegex(ValueError, "schema_sha256"):
            Interpretation(__file__, __file__)


class ReferenceBranchTest(unittest.TestCase):
    def branches(self, bounds):
        # 생성 분기 함수 하나를 분리해 검사하는 최소 가상 입력이다.
        base = {"type": "object", "required": ["changes", "references"],
                "properties": {}, "additionalProperties": False}
        return [b["properties"] for b in _reference_branches(base, bounds)]

    def test_empty_references_exclude_relative_price(self):
        choices = self.branches({"maxItems": 0})
        self.assertEqual(len(choices), 1)
        self.assertEqual(choices[0]["changes"]["items"], {"$ref": "#/$defs/ordinary"})

    def test_relative_price_permits_only_one_reference(self):
        choices = self.branches({"minItems": 1})
        self.assertEqual(len(choices), 2)
        self.assertEqual(choices[0]["references"]["minItems"], 1)
        self.assertEqual(choices[1]["changes"]["items"], {"$ref": "#/$defs/change"})
        self.assertEqual(choices[1]["references"]["minItems"], 1)
        self.assertEqual(choices[1]["references"]["maxItems"], 1)
