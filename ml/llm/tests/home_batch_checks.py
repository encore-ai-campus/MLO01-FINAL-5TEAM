"""Contract checks against the shared reason rules using synthetic generator outputs."""
import unittest

from ml.llm.tests import home_reason_checks
from ml.llm.daily_verification import verify_saved


class BatchChecks(unittest.TestCase):
    def setUp(self):
        self.data = home_reason_checks.HomeChecks()
        self.data.setUp()

    def test_empty_is_a_rejected_sentence_not_a_failed_batch(self):
        f = self.data
        f.generate.side_effect = ["", "  ", *f.good[2:]]
        result = f.run_rows(f.rows)
        self.assertEqual(result.metrics()["rejection_counts"], {"empty": 2})
        self.assertEqual([s.text for s in result.approved], f.good[2:])
        self.assertEqual((result.generated, result.pass_rate), (6, 4 / 6))
        verify_saved(result, result.approved)

    def test_price_delta_cannot_be_used_as_a_price_or_repeated(self):
        f = self.data
        for text in ("가격이 10원으로 내려갔어요", "가격이 10원에서 내려갔어요", "가격이 10원10원 내렸어요"):
            with self.subTest(text=text):
                f.generate.return_value = text
                result = f.run_rows(f.rows[-1:])
                self.assertEqual(result.approved, ())
                self.assertEqual(result.metrics()["rejection_counts"], {"misused_number": 1})

    def test_local_slot_rejection_and_common_rejection_are_counted_once(self):
        f = self.data
        f.generate.side_effect = ["자주 보신 {브랜드} {브랜드} 상품이에요", "가격이 15원 내렸어요"]
        result = f.run_rows([f.rows[0], f.rows[-1]])
        self.assertEqual(result.metrics()["rejection_counts"], {"invalid_slot": 1, "different_number": 1})
        self.assertEqual(result.rejected, result.generated)
        self.assertEqual(result.pass_rate, 0)

    def test_incompatible_run_is_detected_before_generation(self):
        f = self.data
        f.stats["replay_run_id"] = "another-run"
        f.blocked(f.rows[-1])

    def test_invalid_generator_contract_still_stops_the_batch(self):
        f = self.data
        for value in (None, 0, b"", "\ud800"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                f.generate.return_value = value
                f.run_rows(f.rows[:1])

    def test_summary_has_no_generated_content_and_no_shared_mutable_state(self):
        f = self.data
        f.generate.return_value = f.good[0]
        result = f.run_rows(f.rows[:1])
        metrics = result.metrics()
        self.assertNotIn(f.good[0], str(metrics))
        metrics["rejection_counts"]["empty"] = 2
        self.assertEqual(result.metrics()["rejection_counts"], {})
        self.assertIsNone(f.run_rows([]).pass_rate)
