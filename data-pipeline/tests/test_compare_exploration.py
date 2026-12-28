import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data09'))
from compare_exploration import compare


class RawComparison(unittest.TestCase):
    def setUp(self):
        self.snapshot = dict(run="r", model="m", slot=10, cutoff="2019-11-01T00:01:00Z",
                             items={"42": [1, 1]})
        show = dict(log_id="a", log_type="impression", replay_run_id="r", rec_model_version="m",
                    product_id="42", schema_version="3", is_exploration=True, raw_session_id="s",
                    source="web", request_id="q", position=10, is_fallback=False,
                    replay_clock_at="2019-11-01T00:00:00Z", produced_at="2026-12-17T01:00:00Z")
        click = dict(show, log_id="b", log_type="click", impression_id="a")
        self.rows = [show, click, click, dict(click, log_id="c"), dict(show, position=9),
                     dict(show, log_id="d", replay_clock_at=self.snapshot["cutoff"])]

    def test_duplicate_clicks(self):
        self.assertEqual(compare(self.rows, self.snapshot, run="r", model="m"),
                         dict(impressions=1, clicked_impressions=1, products=1, mismatches=0))

    def test_refuse_mismatch_or_no_click(self):
        for rows, snapshot in [(self.rows[:1], self.snapshot),
                               (self.rows, dict(self.snapshot, items={"42": [1, 2]}))]:
            with self.assertRaises(ValueError):
                compare(rows, snapshot, run="r", model="m")
