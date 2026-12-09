"""Approved fixed historical evaluation does not change ordinary replay cadence."""
import unittest
from copy import deepcopy
from ml.retraining.steps import load_targets, recommendation_window, run_inputs, validate_training_input
from ml.retraining.tests.test_steps import quality, request, selection


class FixedEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.context = {**request("rec_model"), "targets": load_targets(),
            "evaluation_mode": "fixed_official", "fixed_input_sha256": "c" * 64,
            "evaluation_period_utc": ["2019-11-27T00:00:00Z", "2019-11-30T00:00:00Z"],
            "cutoff_utc": "2019-11-27T00:00:00Z"}

    def test_fixed_period_accepts_three_days_without_changing_six_hour_cadence(self):
        start, end = recommendation_window(self.context, self.context["evaluation_period_utc"])
        self.assertEqual((end-start).total_seconds(), 72*3600)
        self.assertEqual(self.context["targets"]["T-RET-07"]["demo_replay_hours"], 6)

    def test_actual_manifest_checksum_is_required_in_selection(self):
        selected = {**selection(self.context), "relation_data_version": "c" * 64}
        self.assertEqual(validate_training_input(self.context, selected), selected)
        with self.assertRaisesRegex(ValueError, "pinned official manifest"):
            validate_training_input(self.context, {**selected, "relation_data_version": "d" * 64})

    def test_normal_demo_still_rejects_three_days(self):
        context = {**self.context, "evaluation_mode": "replay"}
        with self.assertRaisesRegex(ValueError, "demo replay cycle"):
            recommendation_window(context, context["evaluation_period_utc"])

    def test_fixed_mode_does_not_implicitly_change_normal_operation(self):
        with self.assertRaises(ValueError):
            recommendation_window({**self.context, "mode": "normal"}, self.context["evaluation_period_utc"])

    def test_wrong_period_hash_or_model_stops(self):
        for change in ({"fixed_input_sha256": None}, {"model": "conversion_model"},
                       {"evaluation_period_utc": ["2019-11-28T00:00:00Z", "2019-12-01T00:00:00Z"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                recommendation_window({**self.context, **change}, self.context["evaluation_period_utc"])

    def test_reserved_december_still_cannot_be_selected(self):
        period = ["2019-11-30T00:00:00Z", "2019-12-03T00:00:00Z"]
        with self.assertRaisesRegex(ValueError, "reserved December"):
            recommendation_window({**self.context, "evaluation_period_utc": period}, period)

    def test_unknown_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown"):
            recommendation_window({**self.context, "evaluation_mode": "other"}, self.context["evaluation_period_utc"])

    def test_fixed_mode_is_checked_before_training(self):
        context = {**self.context, "previous_cutoff_utc": None}
        self.assertEqual(run_inputs(context, quality(), load_targets())["evaluation_mode"], "fixed_official")
        for change in ({"fixed_input_sha256": None}, {"evaluation_mode": "other"},
                       {"evaluation_period_utc": ["2019-11-20T00:00:00Z", "2019-11-30T00:00:00Z"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                run_inputs({**context, **change}, quality(), load_targets())


if __name__ == "__main__":
    unittest.main()
