"""Run explicitly with the same Draft 2020-12 validator used for model comparisons."""
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


STAMP = "2019-11-28T00:00:00.000Z"


def rank(**changes):
    return dict(evidence_id="one", kind="sales_rank", label="판매 순위", source_version="sales",
                cutoff_utc=STAMP, allowed_expressions=["판매 순위"],
                datum=dict(type="number", value="1", unit="", value_num=1, value_max=None)) | changes


def product(pid="11", **changes):
    data = dict(product_id=pid, category_key="phone", facts=[rank()]) | changes
    return json.dumps(data, ensure_ascii=False)


class DailyContractChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.daily_reasons import Day, prepare_reasons

        self.day = Day("run", "bundle", "sales", datetime(2019, 11, 28, tzinfo=timezone.utc))
        self.prepare = prepare_reasons
        self.generate = Mock(return_value="방금 본 {category} 상품이에요")
        self.check = Mock(return_value=True)

    def run_batch(self, inputs):
        return self.prepare(self.day, inputs, generate=self.generate, check=self.check)

    def test_only_explicitly_approved_templates_are_released(self):
        self.generate.side_effect = ["승인 {category}", "탈락 문장"]
        self.check.side_effect = [True, False]
        result = self.run_batch([("session_interest", product()), ("cf", product())])
        self.assertEqual((result.generated, result.passed, result.rejected, result.pass_rate), (2, 1, 1, .5))
        row, = result.approved
        self.assertEqual((row.day, row.product_id, row.kind, row.text),
                         (self.day, "11", "session_interest", "승인 {category}"))
        self.assertNotIn("탈락 문장", repr(result))
        self.assertEqual(self.check.call_count, 2)

    def test_run_metrics_omit_text_and_bind_the_day_and_versions(self):
        self.check.return_value = False
        result = self.run_batch([("cf", product())])
        self.assertEqual(result.metrics(), {
            "replay_run_id": "run", "generation_version": "bundle", "source_version": "sales",
            "cutoff_utc": self.day.cutoff_utc.isoformat(), "generated": 1,
            "passed": 0, "rejected": 1, "pass_rate": 0.0,
        })

    def test_unmodified_input_and_text_reach_the_checker(self):
        raw = product() + "\n"
        self.generate.return_value = " 원문 {category} "
        result = self.run_batch([("cf", raw)])
        request, = self.generate.call_args.args
        self.assertEqual((request.product_json, request.kind, request.product_id), (raw, "cf", "11"))
        self.check.assert_called_once_with(request, self.generate.return_value)
        self.assertEqual(result.approved[0].text, self.generate.return_value)
        with self.assertRaises(FrozenInstanceError):
            request.product_id = "13"

    def test_empty_batch_has_no_pass_rate(self):
        result = self.run_batch([])
        self.assertEqual((result.generated, result.approved, result.pass_rate), (0, (), None))
        self.generate.assert_not_called()
        self.check.assert_not_called()

    def test_failed_check_is_not_a_fallback_sentence_for_storage(self):
        self.check.return_value = False
        result = self.run_batch([("session_interest", product())])
        self.assertEqual((result.approved, result.rejected, result.pass_rate), ((), 1, 0))

    def test_checker_must_return_an_actual_boolean(self):
        for invalid in (1, 0, "pass", {"passed": True}, None):
            self.check.return_value = invalid
            with self.subTest(result=invalid), self.assertRaises(ValueError):
                self.run_batch([("cf", product())])

    def test_a_checker_error_cannot_release_partial_output(self):
        self.check.side_effect = [True, RuntimeError("test checker unavailable")]
        with self.assertRaises(RuntimeError):
            self.run_batch([("cf", product()), ("cf", product("12"))])
        self.assertEqual(self.check.call_count, 2)

    def test_generation_failure_is_not_a_pass_or_pm_rejection(self):
        self.generate.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.run_batch([("cf", product())])
        self.check.assert_not_called()

    def test_invalid_model_content_never_reaches_checker(self):
        for text in ("  ", None, b"not text", "\ud800"):
            self.generate.return_value = text
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.run_batch([("cf", product())])
        self.check.assert_not_called()

    def test_duplicate_product_and_kind_fail_before_any_generation(self):
        with self.assertRaises(ValueError):
            self.run_batch([("cf", product()), ("cf", product(category_key="other"))])
        self.generate.assert_not_called()

    def test_unbound_or_malformed_product_rows_are_rejected(self):
        for row in [("", product()), ("cf",), ("cf", product("011")), ("cf", product(11)),
                    ("cf", product(user_id=5)), ("cf", product(facts=[rank(kind="unknown")])),
                    ("cf", '{"product_id":"13",' + product()[1:]), ("cf", product(facts=[rank(), rank(label="다른 근거")]))]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.run_batch([row])
        self.generate.assert_not_called()

    def test_statistics_must_match_the_day_close_and_published_version(self):
        for invalid in [rank(source_version="other"), rank(cutoff_utc="2019-11-27T00:00:00.000Z"),
                        rank(cutoff_utc="2019-11-28T00:00:00.001Z"), rank(cutoff_utc=None)]:
            with self.subTest(row=invalid), self.assertRaises(ValueError):
                self.run_batch([("cf", product(facts=[invalid]))])
        self.generate.assert_not_called()

    def test_fixed_attribute_and_current_price_have_distinct_time_rules(self):
        attr = rank(kind="attribute", cutoff_utc=None, source_version="attributes")
        price = rank(kind="price", evidence_id="two", source_version="price-history")
        raw = product(facts=[attr, price])
        self.assertEqual(self.run_batch([("cf", raw)]).passed, 1)
        future = price | {"cutoff_utc": "2019-11-28T00:00:00.001Z"}
        with self.assertRaises(ValueError):
            self.run_batch([("cf", product(facts=[future]))])
        self.assertEqual(self.generate.call_count, 1)

    def test_mismatched_rank_reversed_range_and_nonfinite_number_are_rejected(self):
        datum = rank()["datum"]
        for invalid in [rank(datum=datum | {"value_num": 2}),
                        rank(kind="co_purchase", datum=datum | {"type": "range", "value_max": 0}),
                        rank(datum=datum | {"value_num": float("inf")})]:
            with self.subTest(fact=invalid), self.assertRaises(ValueError):
                self.run_batch([("cf", product(facts=[invalid]))])
        self.generate.assert_not_called()

    def test_only_the_pinned_lf_and_crlf_schema_bytes_are_accepted(self):
        path = Path(__file__).resolve().parents[3] / "libs/llm/evidence.schema.json"
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        for data in (raw, raw.replace(b"\n", b"\r\n")):
            with patch("ml.llm.daily_reasons.SCHEMA", Mock(read_bytes=Mock(return_value=data))):
                self.assertEqual(self.run_batch([("cf", product())]).passed, 1)
        with patch("ml.llm.daily_reasons.SCHEMA", Mock(read_bytes=Mock(return_value=raw + b" "))):
            with self.assertRaisesRegex(ValueError, "schema"):
                self.run_batch([("cf", product())])

    def test_both_callbacks_are_required_before_any_model_call(self):
        with self.assertRaises(ValueError):
            self.prepare(self.day, [("cf", product())], generate=self.generate, check=None)
        self.generate.assert_not_called()


def price_change(**changes):
    datum = dict(type="number", value="-10", unit="원", value_num=-10, value_max=None)
    return rank(kind="price_change", label="가격 변화", allowed_expressions=["가격이 내렸어요"],
                datum=datum | changes)


class PriceDropContractChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.daily_reasons import Day, prepare_price_drops

        self.day = Day("run", "bundle", "sales", datetime(2019, 11, 28, tzinfo=timezone.utc))
        self.prepare = prepare_price_drops
        self.generate = Mock(return_value="가격이 10원 내렸어요")
        self.check = Mock(return_value=None)
        self.raw = product(facts=[price_change()])

    def batch(self, rows):
        return self.prepare(self.day, rows, generate=self.generate, check_reason_text=self.check)

    def test_only_the_decrease_is_supplied_even_if_current_price_is_present(self):
        price = rank(evidence_id="two", kind="price", datum=rank()["datum"] | dict(value="90", value_num=90))
        result = self.batch([product(facts=[price, price_change()])])
        self.check.assert_called_once_with("price_drop", self.generate.return_value, numbers=("10원",))
        self.assertEqual(result.passed, 1)

    def test_rejection_strings_never_mean_approval(self):
        for code in ("misused_number", "different_number", "unknown_word", "new_reason"):
            with self.subTest(code=code):
                self.check.return_value = code
                result = self.batch([self.raw])
                self.assertEqual((result.approved, result.rejected), ((), 1))

    def test_invalid_checker_response_aborts_the_batch(self):
        for value in (True, False, 0, "", "  "):
            self.check.return_value = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.batch([self.raw])

    def test_invalid_or_ambiguous_change_stops_all_generation(self):
        two = price_change() | dict(evidence_id="two")
        invalid = [[], [rank()], [price_change(), two], [price_change(value="10", value_num=10)],
                   [price_change(value="0", value_num=0)], [price_change(value="-9")],
                   [price_change(value="-100", value_num=-100, unit="%")],
                   [price_change(type="range", value_max=-1)], [price_change(value="-10원으로")]]
        for facts in invalid:
            with self.subTest(facts=facts), self.assertRaises(ValueError):
                self.batch([self.raw, product("12", facts=facts)])
        self.generate.assert_not_called()

    def test_preserves_decimal_display_and_never_infers_a_unit_or_a_percentage(self):
        for unit, expected in [("%", ("1.50%",)), ("원", ("1.50원",)), ("", ()), ("원으로", ())]:
            with self.subTest(unit=unit):
                self.generate.return_value = "최근 가격이 내려갔어요"
                self.batch([product(facts=[price_change(value="-1.50", value_num=-1.5, unit=unit)])])
                self.check.assert_called_with("price_drop", self.generate.return_value, numbers=expected)

    def test_price_change_cannot_round_to_the_displayed_value(self):
        raw = product(facts=[price_change(value="-1.5", value_num=-1.5)])
        with self.assertRaises(ValueError):
            self.batch([raw.replace(': -1.5,', ': -1.50000000000000001,')])
        self.generate.assert_not_called()
