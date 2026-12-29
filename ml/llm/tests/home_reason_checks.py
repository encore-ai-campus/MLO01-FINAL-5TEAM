"""Offline contract tests with the real common checker and simulated daily evidence."""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import unittest
from unittest.mock import Mock, patch

from ml.llm.daily_reasons import Day
from ml.llm.tests.daily_contract_checks import product, rank, price_change
from ml.llm.home_reasons import CategoryLimit, DailySources, prepare_home_reasons


def fact(kind, value, number, **kw):
    return rank(kind=kind, datum=dict(type="number", value=value, value_num=number, unit="", value_max=None), **kw)


def brand():
    return rank(kind="attribute", cutoff_utc=None, label="브랜드", source_version="catalog",
                datum=dict(type="enum", value="sample", value_num=None, unit="", value_max=None))


class HomeChecks(unittest.TestCase):
    def setUp(self):
        self.day = Day("test", "template", "sales", datetime(2019, 11, 28, tzinfo=timezone.utc))
        self.stats = dict(product_id=11, cutoff_utc="2019-11-28 00:00:00+00", source_version="sales",
                          co_purchases=[(12, 3)], price_change=-10.0, view_to_purchase=0.12, viewed_sessions=100, converted_sessions=12)
        self.lookup = Mock(return_value=self.stats)
        self.limit = CategoryLimit(self.day, "phone", Decimal("90"), inclusive=True)
        self.generate = Mock()
        self.opts = dict(behavior=self.lookup, minimum_ratio=Decimal("0.12"), brand_label="브랜드",
                         category_limit=lambda day, key: self.limit)
        self.rows = [
            ("viewed_brand", product(facts=[brand()])),
            ("viewed_category", product(facts=[])),
            ("co_purchase", product(facts=[])),
            ("view_to_purchase", product(facts=[])),
            ("low_price", product(facts=[fact("price", "90", 90)])),
            ("price_drop", product(facts=[price_change()])),
        ]
        self.good = ["자주 보신 {브랜드} 상품이에요", "자주 보신 {카테고리} 종류예요",
                     "방금 본 상품과 함께 산 상품이에요", "보고 나서 많이 사는 상품이에요",
                     "이 종류에서 저렴한 편이에요", "가격이 10원 내렸어요"]

    def run_rows(self, rows, **opts):
        return prepare_home_reasons(self.day, rows, generate=self.generate, sources=DailySources(**(self.opts | opts)))

    def blocked(self, row, **opts):
        with self.assertRaises(ValueError):
            self.run_rows([("viewed_category", product("99", facts=[])), row], **opts)
        self.generate.assert_not_called()

    def test_all_six_and_no_personal_values(self):
        self.generate.side_effect = self.good
        result = self.run_rows(self.rows)
        self.assertEqual([s.text for s in result.approved], self.good)
        self.assertEqual(result.metrics()["pass_rate"], 1)
        self.lookup.assert_called_once_with(self.day, 11)
        for call in self.generate.call_args_list:
            prompt, = call.args
            self.assertNotIn("sample", repr(prompt))
            self.assertFalse(hasattr(prompt, "product_json"))
            self.assertTrue(prompt.claims)
        self.assertEqual(self.generate.call_args_list[-1].args[0].numbers, ("10원",))

    def test_harmful_or_wrong_claims_never_published(self):
        self.generate.side_effect = ["자주 보신 {카테고리} 종류예요", "자주 보신 sample 상품이에요",
                                     "방금 본 상품과 함께 산 3개 상품이에요", "본 사람 중 15%가 보고 샀어요",
                                     "가장 저렴해요", "가격이 10원으로 내려갔어요"]
        result = self.run_rows(self.rows)
        self.assertEqual((result.generated, result.rejected, result.approved), (6, 6, ()))

    def test_only_a_single_expected_slot_or_generic_phrase(self):
        self.generate.side_effect = ["자주 보신 {브랜드} {브랜드} 상품이에요", "자주 보신 종류예요"]
        result = self.run_rows(self.rows[:2])
        self.assertEqual([s.kind for s in result.approved], ["viewed_category"])

    def test_valid_identity_and_label_required(self):
        self.blocked(self.rows[0], brand_label=None)
        self.blocked(self.rows[0], brand_label="제조국")
        self.blocked(("viewed_brand", product(facts=[brand() | {"datum": brand()["datum"] | {"value": " "}}])))
        self.blocked(("viewed_category", product(category_key=None)))
        self.blocked(("cf", product()))
        self.blocked(("viewed_category", product(facts=[rank(kind="interest")])))

    def test_pair_must_be_positive_distinct_and_unambiguous(self):
        for pairs in ([], [(11, 1)], [(0, 1)], [(12, 0)], [(12, True)], [(12, 1), (12, 2)], [(13,)]):
            self.stats["co_purchases"] = pairs
            self.blocked(self.rows[2])

    def test_snapshot_must_belong_to_product_day_and_version(self):
        for diff in [dict(product_id=12), dict(product_id=True), dict(source_version="other"),
                     dict(cutoff_utc="2019-11-27T00:00:00Z"), dict(cutoff_utc=None)]:
            self.lookup.return_value = self.stats | diff
            self.blocked(self.rows[2])
        self.blocked(self.rows[2], behavior=None)
        self.lookup.return_value = None
        self.blocked(self.rows[3])

    def test_ratio_has_no_default(self):
        for limit in (None, Decimal("0.12000001"), Decimal("NaN"), Decimal("-0.1"), True, 0.12):
            self.blocked(self.rows[3], minimum_ratio=limit)

    def test_ratio_needs_verified_denominator_and_nonempty_purchases(self):
        for values in [(0, 0, None), (12, 100, None), (12, 100, 12), (13, 100, .12),
                       (0, 10, 0), (12, 10, 1.2), (True, 10, .1)]:
            self.stats.update(zip(("converted_sessions", "viewed_sessions", "view_to_purchase"), values))
            self.blocked(self.rows[3], minimum_ratio=Decimal("0"))

    def test_only_exact_percent_is_permitted(self):
        self.generate.return_value = "본 사람 중 12%가 보고 샀어요"
        self.assertEqual(self.run_rows([self.rows[3]]).passed, 1)
        self.stats.update(converted_sessions=1, viewed_sessions=3, view_to_purchase=1/3)
        self.generate.return_value = "본 사람 중 33%가 보고 샀어요"
        self.assertEqual(self.run_rows([self.rows[3]]).passed, 0)
        self.assertEqual(self.generate.call_args.args[0].numbers, ())

    def test_comparison_group_and_policy_must_be_explicit(self):
        self.blocked(self.rows[4], category_limit=None)
        for diff in [dict(category_key="other"), dict(day=replace(self.day, replay_run_id="other")),
                     dict(maximum=Decimal("89.99")), dict(maximum=Decimal("NaN")),
                     dict(inclusive=False), dict(inclusive=1)]:
            self.blocked(self.rows[4], category_limit=lambda d, k: replace(self.limit, **diff))
        self.blocked(("low_price", product(facts=[])))

    def test_no_passing_an_unrelated_metric_as_a_rate(self):
        self.generate.return_value = "본 사람 중 1%가 보고 샀어요"
        self.assertEqual(self.run_rows([("view_to_purchase", product())]).passed, 0)

    def test_error_is_not_partial_success(self):
        self.generate.side_effect = [self.good[0], RuntimeError("timeout")]
        with self.assertRaises(RuntimeError):
            self.run_rows(self.rows[:2])

    def test_zero_inputs(self):
        self.assertIsNone(self.run_rows([]).pass_rate)
        self.generate.assert_not_called()

    def test_only_the_bound_price_change_reaches_generator(self):
        self.stats["price_change"] = -11
        with self.assertRaises(ValueError):
            self.run_rows([self.rows[-1]])
        self.generate.assert_not_called()

    def test_unavailable_statistic_is_not_a_price_drop(self):
        for missing in (None, True, 0, 10):
            self.stats["price_change"] = missing
            with self.assertRaises(ValueError):
                self.run_rows([self.rows[-1]])
        self.generate.assert_not_called()

    def test_checker_is_not_a_bool_callback(self):
        self.generate.return_value = self.good[0]
        with patch("libs.llm.reason_check.check_reason_text", return_value=False):
            with self.assertRaises(ValueError):
                self.run_rows(self.rows[:1])

    def test_ambiguous_peer_count_and_mismatched_rate_are_not_used(self):
        self.stats["co_purchases"] = [[11, 1]]
        self.blocked(self.rows[2])
        self.stats.update(converted_sessions=1, viewed_sessions=2, view_to_purchase=.5001)
        self.blocked(self.rows[3])

    def test_absolute_changes_cannot_validate_a_percentage(self):
        self.blocked(("price_drop", product(facts=[price_change(unit="%")])))
