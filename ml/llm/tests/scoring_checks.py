"""319번 실제 공용 형식과 PM 분류표를 사용하는 가상 응답 채점 시험."""
import io
import os
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from ml.llm import __main__ as cli
from ml.llm.generation import DEFAULT_SCHEMA_PATH, Interpretation
from ml.llm.tests.contract_checks import encode, example

BAG = "accessories.bag"
WALLET = "accessories.wallet"
UMBRELLA = "accessories.umbrella"


def answer(required, optional):
    return {"required": required, "optional": optional}


def raw(*keys):
    return encode(example(categories=list(keys)))


def pm_example():
    return {
        "questions": {
            "partial": answer([BAG, WALLET], []),
            "extra": answer([BAG], [WALLET]),
            "optional": answer([], [WALLET]),
            "outside": answer([], []),
        },
        "models": {"first": {
            "partial": raw(BAG), "extra": raw(BAG, UMBRELLA),
            "optional": raw(WALLET), "outside": raw(),
        }},
    }


class CategoryScoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = os.environ.get("ML_INTERPRETATION_SCHEMA", DEFAULT_SCHEMA_PATH)
        cls.catalog = os.environ["ML_CATEGORY_GROUPS"]
        cls.contract = Interpretation(cls.schema, cls.catalog)

    def compare(self, batch):
        from ml.llm.scoring import score_categories

        return score_categories(self.contract, encode(batch))["models"]

    def one(self, label, response):
        return self.compare({"questions": {"q": label}, "models": {"m": {"q": response}}})["m"]

    def check_fraction(self, metric, hits, total):
        self.assertEqual(metric, {"numerator": hits, "denominator": total,
                                  "value": hits / total if total else None})

    def cli_score(self, data):
        argv = ["ml.llm", "score", str(self.schema), self.catalog]
        with patch("sys.argv", argv), patch("sys.stdin") as stdin, patch.object(cli, "emit") as emit:
            stdin.buffer.read.return_value = data
            self.assertEqual(cli.main(), 0)
            emit.assert_called_once()
            return emit.call_args.args[0]

    def test_score_command_uses_pm_counts(self):
        result = self.cli_score(encode(pm_example()).encode())
        self.assertEqual(result["generation_sha256"], self.contract.generation_sha256)
        first = result["models"]["first"]
        self.check_fraction(first["group_accuracy"], 2, 3)
        self.check_fraction(first["precision"], 3, 4)
        self.check_fraction(first["exact_match_rate"], 2, 4)
        self.assertEqual(first["failures"], {})

    def test_comparison_uses_same_labels_and_question_ids_despite_row_order(self):
        batch = pm_example()
        batch["models"]["after"] = {
            "outside": raw(), "optional": raw(WALLET),
            "extra": raw(WALLET, BAG), "partial": raw(WALLET, BAG),
        }
        result = self.compare(batch)
        self.check_fraction(result["first"]["group_accuracy"], 2, 3)
        self.check_fraction(result["after"]["group_accuracy"], 3, 3)
        self.check_fraction(result["after"]["precision"], 5, 5)
        self.check_fraction(result["after"]["exact_match_rate"], 4, 4)

    def test_every_confirmed_key_is_accepted(self):
        keys = self.contract.categories
        self.assertEqual(len(keys), 270)
        hits = self.compare({"questions": {k: answer([k], []) for k in keys},
                             "models": {"m": {k: raw(k) for k in keys}}})["m"]
        for field in ("group_accuracy", "precision", "exact_match_rate"):
            self.check_fraction(hits[field], 270, 270)

    def test_optional_prediction_cannot_replace_a_required_key(self):
        result = self.one(answer([BAG], [WALLET]), raw(WALLET))
        self.check_fraction(result["group_accuracy"], 0, 1)
        self.check_fraction(result["precision"], 1, 1)
        self.check_fraction(result["exact_match_rate"], 0, 1)

    def test_only_optional_needs_a_nonempty_subset(self):
        for keys, hits, exact in (([], 0, 0), ([WALLET], 1, 1), ([WALLET, BAG], 1, 0)):
            with self.subTest(keys=keys):
                result = self.one(answer([], [WALLET]), raw(*keys))
                self.check_fraction(result["group_accuracy"], 0, 0)
                self.check_fraction(result["precision"], hits, len(keys))
                self.check_fraction(result["exact_match_rate"], exact, 1)

    def test_outside_catalog_wrong_prediction_still_counts_in_precision(self):
        result = self.one(answer([], []), raw(BAG))
        self.check_fraction(result["group_accuracy"], 0, 0)
        self.check_fraction(result["precision"], 0, 1)
        self.check_fraction(result["exact_match_rate"], 0, 1)

    def test_failed_requests_remain_in_question_and_required_counts(self):
        batch = pm_example()
        batch["models"]["first"] = {
            "partial": {"failure": "timeout"}, "extra": {"failure": "refused"},
            "optional": {"failure": "truncated"}, "outside": {"failure": "failed"},
        }
        result = self.compare(batch)["first"]
        self.check_fraction(result["group_accuracy"], 0, 3)
        self.check_fraction(result["precision"], 0, 0)
        self.check_fraction(result["exact_match_rate"], 0, 4)
        self.assertEqual(result["failures"], {"timeout": 1, "refused": 1, "truncated": 1, "failed": 1})

    def test_invalid_raw_response_never_counts_as_correct_empty_list(self):
        for value, reason in (
            (raw()[:-1], "invalid_json"),
            ('{"sort":"keep",' + raw()[1:], "duplicate_key"),
            (raw(BAG, BAG), "schema.uniqueItems"),
            (raw(*sorted(self.contract.categories)[:5]), "schema.maxItems"),
            (raw("가방"), "unknown_category"),
        ):
            with self.subTest(reason=reason):
                result = self.one(answer([], []), value)
                self.assertEqual(result["failures"], {reason: 1})
                self.check_fraction(result["exact_match_rate"], 0, 1)

    def test_reject_invalid_reference_instead_of_scoring(self):
        for label in (answer(["가방"], []), answer([BAG], [BAG]), answer([], [WALLET, WALLET]),
                      answer([BAG, BAG], []), answer([None], []), answer(BAG, []),
                      answer(sorted(self.contract.categories)[:5], []), {"required": []}):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.one(label, raw(BAG))

    def test_reject_missing_extra_or_empty_question_sets(self):
        for attempts in ({}, {"q": raw(), "unexpected": raw()}, {"other": raw()}):
            with self.subTest(attempts=attempts), self.assertRaises(ValueError):
                self.compare({"questions": {"q": answer([], [])}, "models": {"m": attempts}})
        for field in ("questions", "models"):
            batch = pm_example()
            batch[field] = {}
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.compare(batch)

    def test_reject_preparsed_or_mislabelled_responses(self):
        for bad in (None, [], example(), {"failure": "ignored"}, {"failure": "failed", "extra": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.one(answer([], []), bad)

    def test_malformed_batch_is_setup_error_without_content_disclosure(self):
        duplicate = b'{"questions":"PrivateValue",' + encode(pm_example()).encode()[1:]
        for bad in (b"\xff", duplicate, b'{"session_id":"PrivateValue"}'):
            output = io.StringIO()
            with self.subTest(bad=bad), redirect_stderr(output), self.assertRaises(SystemExit) as stop:
                self.cli_score(bad)
            self.assertEqual(stop.exception.code, 2)
            self.assertNotIn("PrivateValue", output.getvalue())
