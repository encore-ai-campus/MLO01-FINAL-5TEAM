"""Synthetic replay, publication and display checks. No service or model calls."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import unittest


DAY = datetime(2019, 11, 28, tzinfo=timezone.utc)
BOUNDARY = "2019-11-28T00:00:00.000Z"
WALL = datetime(2026, 12, 29, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)


def summary(**changes):
    return json.dumps(dict(version="test-source", cutoff_utc=DAY.isoformat()) | changes)


class DailyInputTests(unittest.TestCase):
    def test_source_summary_preserves_the_version_and_boundary(self):
        from ml.llm.daily_reasons import Day

        day = Day.from_summary("run", "bundle", summary(), boundary_time_utc=BOUNDARY)
        self.assertEqual(day, Day("run", "bundle", "test-source", DAY))

    def test_the_requested_replay_boundary_must_match_the_source_day(self):
        from ml.llm.daily_reasons import Day

        for stamp in ("2019-11-27T00:00:00Z", "2019-11-29T00:00:00Z"):
            with self.subTest(boundary=stamp), self.assertRaises(ValueError):
                Day.from_summary("run", "bundle", summary(), boundary_time_utc=stamp)

    def test_only_a_dated_utc_day_close_is_accepted(self):
        from ml.llm.daily_reasons import Day

        for stamp in (None, "2019-11-28", "2019-11-28T00:00:00", "2019-11-28T00:00:00+09:00",
                      "2019-11-28T00:00:01Z", "2019-11-28T00:00:00.0000001Z", "2019-02-29T00:00:00Z"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                Day.from_summary("run", "bundle", summary(cutoff_utc=stamp), boundary_time_utc=BOUNDARY)

    def test_unbound_run_generation_and_source_versions_are_rejected(self):
        from ml.llm.daily_reasons import Day

        for run, bundle, version in [("", "model", "v"), ("run", None, "v"), ("run", "model", " ")]:
            with self.subTest(run=run, bundle=bundle), self.assertRaises(ValueError):
                Day.from_summary(run, bundle, summary(version=version), boundary_time_utc=BOUNDARY)

    def test_incomplete_or_ambiguous_summary_fails_before_generation(self):
        from ml.llm.daily_reasons import Day

        for raw in ["{}", "null", {"version": "raw"}, '{"version":"old",' + summary()[1:]]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                Day.from_summary("run", "bundle", raw, boundary_time_utc=BOUNDARY)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        from ml.llm.daily_reasons import Day, Sentence
        from ml.llm.daily_verification import HomeRead

        day = Day.from_summary("run", "bundle", summary(), boundary_time_utc=BOUNDARY)
        yesterday = replace(day, cutoff_utc=DAY - timedelta(days=1), source_version="prior")
        self.older = Sentence(yesterday, "11", "session_interest", "이전 판 {category}")
        self.newer = Sentence(day, "11", "session_interest", "새 판 {category}")
        self.receipts = [(self.newer, WALL), (self.older, WALL - SECOND)]
        self.read = HomeRead("run", "11", "session_interest", DAY + SECOND, WALL)

    def test_rewinding_the_replay_uses_the_previous_sentence_at_equality(self):
        from ml.llm.daily_verification import verify_selection

        verify_selection(self.receipts, self.read, self.newer)
        rewind = replace(self.read, replay_at=DAY, observed_at=WALL + SECOND)
        verify_selection(self.receipts, rewind, self.older)
        with self.assertRaises(ValueError):
            verify_selection(self.receipts, rewind, self.newer)

    def test_not_yet_published_versions_cannot_be_used(self):
        from ml.llm.daily_verification import verify_selection

        read = replace(self.read, observed_at=WALL - SECOND)
        verify_selection(self.receipts, read, self.older)
        with self.assertRaises(ValueError):
            verify_selection(self.receipts, read, self.newer)

    def test_no_prior_version_requires_the_fixed_path(self):
        from ml.llm.daily_verification import verify_selection

        read = replace(self.read, replay_at=self.older.day.cutoff_utc)
        verify_selection(self.receipts, read, None)
        with self.assertRaises(ValueError):
            verify_selection(self.receipts, self.read, None)

    def test_other_runs_products_and_kinds_do_not_supply_a_sentence(self):
        from ml.llm.daily_verification import verify_selection

        for changed in ({"replay_run_id": "other"}, {"product_id": "12"}, {"kind": "cf"}):
            with self.subTest(changed=changed):
                read = replace(self.read, **changed)
                verify_selection(self.receipts, read, None)
                with self.assertRaises(ValueError):
                    verify_selection(self.receipts, read, self.newer)

    def test_modified_sentence_and_ambiguous_cutoff_are_detected(self):
        from ml.llm.daily_verification import verify_selection

        altered = replace(self.newer, text="다른 문장")
        with self.assertRaises(ValueError):
            verify_selection(self.receipts, self.read, altered)
        with self.assertRaises(ValueError):
            verify_selection([*self.receipts, (altered, WALL)], self.read, self.newer)

    def test_timezone_information_is_required_on_both_clocks(self):
        from ml.llm.daily_verification import verify_selection

        for key in ("replay_at", "observed_at"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                read = replace(self.read, **{key: DAY.replace(tzinfo=None)})
                verify_selection(self.receipts, read, self.newer)

    def test_invalid_read_key_cannot_masquerade_as_the_fixed_path(self):
        from ml.llm.daily_verification import verify_selection

        for pid in ("011", "0", " 11", str(2**63)):
            with self.subTest(pid=pid), self.assertRaises(ValueError):
                verify_selection(self.receipts, replace(self.read, product_id=pid), None)

    def test_saved_set_must_match_all_approved_sentences(self):
        from ml.llm.daily_reasons import DailyResult
        from ml.llm.daily_verification import verify_saved

        batch = DailyResult(self.newer.day, 2, (self.newer,))
        verify_saved(batch, [self.newer])
        for saved in ([], [self.older], [self.newer, self.newer], [replace(self.newer, text="탈락")]):
            with self.subTest(saved=saved), self.assertRaises(ValueError):
                verify_saved(batch, saved)


class DisplayTests(unittest.TestCase):
    def test_timeout_hidden_and_previous_only_remain_in_the_denominator(self):
        from ml.llm.daily_verification import home_display

        sample = home_display(4, [1250], timeouts=1, hidden=1, previous_only=1)
        self.assertEqual(sample["over_2500_ms"], 3)
        self.assertFalse(sample["within_target"])
        self.assertIsNone(sample["p95_ms"])

    def test_exactly_95_percent_within_target_and_a_single_slower_visit(self):
        from ml.llm.daily_verification import home_display

        ok = home_display(20, [2500] * 19, timeouts=0, hidden=1, previous_only=0)
        self.assertEqual(ok["p95_ms"], 2500)
        self.assertTrue(ok["within_target"])
        slow = home_display(20, [2500] * 18 + [2501, 2510], timeouts=0, hidden=0, previous_only=0)
        self.assertEqual(slow["p95_ms"], 2501)
        self.assertFalse(slow["within_target"])

    def test_missing_visits_negative_counts_and_unusable_times_are_rejected(self):
        from ml.llm.daily_verification import home_display

        for n, ms, lost in [(0, [], 0), (2, [1], 0), (1, [1, 1], -1), (1, [], True),
                            (1, [True], 0), (1, [float("nan")], 0), (1, [-1], 0)]:
            with self.subTest(ms=ms), self.assertRaises(ValueError):
                home_display(n, ms, timeouts=lost, hidden=0, previous_only=0)
