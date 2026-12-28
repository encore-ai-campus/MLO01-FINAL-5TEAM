"""표준 라이브러리만 쓰는 채점 단위 시험. 실제 원본 대조는 scoring_checks에서 한다."""
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from ml.llm import __main__ as cli
from ml.llm.generation import OutputError
from ml.llm.scoring import score_categories


class ScoringTest(unittest.TestCase):
    def setUp(self):
        self.contract = Mock(categories={"a", "b", "c"}, generation_sha256="unit")
        self.batch = {
            "questions": {
                "two": {"required": ["a", "b"], "optional": []},
                "one": {"required": ["b"], "optional": ["c"]},
            },
            "models": {"unit": {"two": "first", "one": "second"}},
        }

    def scores(self):
        return score_categories(self.contract, json.dumps(self.batch))["models"]["unit"]

    def test_counts_are_pooled_before_division(self):
        self.contract.validate.side_effect = [{"categories": ["a"]}, {"categories": ["b", "c"]}]
        scores = self.scores()
        self.assertEqual(scores["group_accuracy"]["value"], 2 / 3)
        self.assertEqual(scores["precision"]["value"], 1)
        self.assertEqual(scores["exact_match_rate"]["value"], 1 / 2)

    def test_invalid_and_missing_output_keep_their_denominators(self):
        self.contract.validate.side_effect = OutputError("invalid_json")
        self.batch["models"]["unit"]["one"] = {"failure": "timeout"}
        result = self.scores()
        self.assertEqual(result["group_accuracy"], {"numerator": 0, "denominator": 3, "value": 0})
        self.assertIsNone(result["precision"]["value"])
        self.assertEqual(result["exact_match_rate"]["denominator"], 2)
        self.assertEqual(result["failures"], {"timeout": 1, "invalid_json": 1})

    def test_bad_labels_stop_comparison_before_validation(self):
        self.batch["questions"]["one"]["optional"] = ["b"]
        with self.assertRaises(ValueError):
            self.scores()
        self.contract.validate.assert_not_called()

    def test_blank_ids_and_whitespace_are_rejected(self):
        for field, key in (("questions", "two"), ("models", "unit")):
            for invalid in ("", " ", " id", "id "):
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    rows = dict(self.batch[field])
                    rows[invalid] = rows.pop(key)
                    score_categories(self.contract, json.dumps({**self.batch, field: rows}))

    def test_no_score_for_repeated_question_id(self):
        batch = '{"questions":{"q":{},"\\u0071":{}},"models":{}}'
        with self.assertRaisesRegex(OutputError, "duplicate_key"):
            score_categories(self.contract, batch)

    def test_missing_validator_is_a_setup_error(self):
        error = ModuleNotFoundError(name="jsonschema")
        output = io.StringIO()
        with (
            patch("sys.argv", ["ml.llm", "score", "groups.csv"]),
            patch.object(cli, "Interpretation", side_effect=error),
            redirect_stderr(output),
            self.assertRaises(SystemExit) as stop,
        ):
            cli.main()
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("jsonschema", output.getvalue())
