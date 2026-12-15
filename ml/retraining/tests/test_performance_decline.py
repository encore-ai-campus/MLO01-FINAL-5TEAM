"""Boundary cases for the WBS proposal. No training is scheduled."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from ml.retraining.performance_decline import decline_decision, review_performance


def window(day, score=.45, n=1000, retriever_version="synthetic-table", **more):
    return dict(replay_run_id="example", rec_model_version="example-model", ranking_mode="example-mode",
                retriever_version=retriever_version,
                start_utc=f"2019-11-{day:02d}T00:00:00Z", end_utc=f"2019-11-{day + 1:02d}T00:00:00Z",
                valid_purchase_requests=n, ndcg_at_10=score, **more)


class DeclineTests(TestCase):
    def check(self, rows, **overrides):
        settings = dict(period_start_utc="2019-11-01T00:00:00Z", baseline_ndcg=.5,
                        drop_fraction=.1, period_seconds=86400, minimum_requests=1000, consecutive=2)
        return decline_decision(rows, **{**settings, **overrides})

    def test_threshold_is_relative_and_inclusive(self):
        report = self.check([window(1), window(2)])
        self.assertTrue(report["trigger"])
        self.assertEqual(report["ndcg_limit"], .45)
        self.assertFalse(self.check([window(1), window(2, .45001)])["trigger"])

    def test_no_data_one_window_or_distribution_only_cannot_start(self):
        for sample in ([], [window(1)], [window(1, .55, drift=True), window(2, .52, drift=True)]):
            self.assertFalse(self.check(sample)["trigger"])

    def test_short_incomplete_or_missing_window_breaks_the_streak(self):
        for sample in ([window(1), window(2, None, 999), window(3)],
                       [window(1), window(3)], [window(1), window(2, .6), window(3)]):
            self.assertEqual(self.check(sample)["streak"], 1)

    def test_identity_and_order_are_not_silently_corrected(self):
        for changes in ({"replay_run_id": "other"}, {"rec_model_version": "other"},
                        {"retriever_version": "other"},
                        {"ranking_mode": "other"}, {"valid_purchase_requests": True},
                        {"ndcg_at_10": float("nan")}, {"end_utc": "2019-11-03T00:00:00"}):
            with self.assertRaises(ValueError):
                self.check([window(1), {**window(2), **changes}])
        for sample in ([window(1), window(1)], [window(2), window(1)]):
            with self.assertRaises(ValueError):
                self.check(sample)

    def test_direct_windows_require_a_relation_even_when_all_rows_omit_it(self):
        rows = [window(1), window(2)]
        for row in rows:
            del row["retriever_version"]
        with self.assertRaisesRegex(ValueError, "retriever_version"):
            self.check(rows)
        for invalid in (None, "", " ", 1):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "retriever_version"):
                self.check([window(1), window(2, retriever_version=invalid)])

    def test_direct_windows_align_to_the_declared_origin_not_the_first_row(self):
        rows = [window(1), window(2)]
        for row in rows:
            for key in ("start_utc", "end_utc"):
                row[key] = row[key].replace("T00:", "T01:")
        with self.assertRaisesRegex(ValueError, "align"):
            self.check(rows)
        self.assertTrue(self.check(rows, period_start_utc="2019-11-01T01:00:00Z")["trigger"])
        self.assertTrue(self.check([window(2), window(3)])["trigger"])
        with self.assertRaisesRegex(ValueError, "align"):
            self.check([window(1), window(2)], period_start_utc="2019-11-02T00:00:00Z")

    def test_direct_origin_must_be_explicit_utc_in_november(self):
        for origin in (None, "2019-10-31T00:00:00Z", "2019-12-01T00:00:00Z", "2019-11-01T00:00:00"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.check([window(1), window(2)], period_start_utc=origin)

    def test_no_full_window_at_month_end_cannot_trigger(self):
        result = self.check([], period_start_utc="2019-11-30T23:00:00Z")
        self.assertFalse(result["trigger"])
        self.assertEqual(result["reason"], "no_windows")

    def test_settings_are_required(self):
        for changes in ({"baseline_ndcg": 0}, {"minimum_requests": -1}, {"period_seconds": 0},
                        {"consecutive": False}, {"consecutive": 1}, {"drop_fraction": 1.1}):
            with self.assertRaises(ValueError):
                self.check([window(1)], **changes)

    def test_direct_windows_cannot_include_october_or_december(self):
        for start, end in (("2019-10-31", "2019-11-01"), ("2019-12-01", "2019-12-02")):
            with self.subTest(start=start), self.assertRaises(ValueError):
                self.check([{**window(1), "start_utc": start + "T00:00:00Z",
                             "end_utc": end + "T00:00:00Z"}])


class ReplayReviewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.scope = dict(replay_run_id="example", rec_model_version="example-model",
                          ranking_mode="example-mode", retriever_version="synthetic-table")
        self.options = dict(scope=self.scope, cutoff_utc="2019-11-03T00:00:00Z",
                            policy=dict(baseline_ndcg=.5, drop_fraction=.1, period_seconds=86400,
                                        minimum_requests=1000, consecutive=2))
        self.windows = [window(d, normal_requests=1001,
                               pending=1, boundary=0, without_purchase=0, excluded=0,
                               available_at_utc=window(d)["end_utc"]) for d in (1, 2)]
        self.period = [self.windows[0]["start_utc"], self.options["cutoff_utc"]]
        self.report = {"replay_run_id": "example", "period_utc": self.period,
                       "recommendation": {"windows": self.windows}}

    def save(self, name, data):
        path = self.root / name
        contents = json.dumps(data).encode()
        path.write_bytes(contents)
        return {"path": str(path), "sha256": sha256(contents).hexdigest()}

    def review(self):
        return review_performance(self.save("performance", self.report), **self.options)

    def test_report_rejects_missing_relation_instead_of_skipping_the_row(self):
        del self.windows[1]["retriever_version"]
        with self.assertRaisesRegex(ValueError, "retriever_version"):
            self.review()
        self.windows[1]["retriever_version"] = " "
        with self.assertRaisesRegex(ValueError, "retriever_version"):
            self.review()

    def test_windows_are_aligned_to_the_report_origin_even_when_latest_is_missing(self):
        self.period[1] = self.options["cutoff_utc"] = "2019-11-04T00:00:00Z"
        self.assertEqual(self.review()["reason"], "missing_latest_window")
        for row in self.windows:
            for name in ("start_utc", "end_utc", "available_at_utc"):
                row[name] = row[name].replace("00:00:00Z", "00:00:01Z")
        with self.assertRaisesRegex(ValueError, "align"):
            self.review()
        self.period[0] = "2019-11-01T00:00:01Z"
        self.assertTrue(self.review()["trigger"])
        self.period[1] = self.options["cutoff_utc"] = "2019-11-04T00:00:01Z"
        self.assertEqual(self.review()["reason"], "missing_latest_window")

    def test_distribution_is_a_separate_diagnostic_not_a_trigger(self):
        diagnostic = dict(replay_run_id="example", period_utc=self.period,
                          metrics=[dict(indicator="synthetic", measured=.9, threshold=.6)])
        ref = self.save("drift", diagnostic)
        self.options["distribution"] = ref
        self.assertTrue(self.review()["trigger"])
        self.windows[1]["ndcg_at_10"] = .5
        result = self.review()
        self.assertFalse(result["trigger"])
        self.assertEqual(result["distribution"]["sha256"], ref["sha256"])
        Path(ref["path"]).write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.review()
        self.options["distribution"] = self.save("drift", dict(diagnostic, replay_run_id="other"))
        with self.assertRaisesRegex(ValueError, "distribution"):
            self.review()

    def handoff(self, change=lambda rows: rows, replay="example", last=2):
        # Synthetic ZIP with the same column layout and UTF-8 BOM as the handoff.
        path = self.root / "handoff.zip"
        rows = [f"2019-11-0{day},{feature},0.25,0.05,0.1,0.01," + ("" if feature == "price" else "0")
                for day in (1, 2) for feature in ("price", "brand", "category", "event_type", "event_hour_utc")]
        header = "day_utc,feature,psi,js_bits,total_variation,missing_rate_increase,unseen_rate"
        with ZipFile(path, "w") as bundle:
            bundle.writestr("02_handoff/02-05.md", f"실행 `{replay}` · 11월 1~{last}일 UTC · 원본")
            bundle.writestr("02_handoff/02-drift.csv", "\r\n".join([header, *change(rows)]).encode("utf-8-sig"))
            bundle.writestr("02_handoff/02-controls.csv", "not an observed window")
        self.options["distribution"] = {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}

    def test_zip_diagnostics_preserve_decision_and_do_not_count_controls(self):
        self.handoff()
        result = self.review()
        self.assertTrue(result["trigger"])
        rows = result["distribution"]["metrics"]["observations"]
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["alerts"], {"psi": "critical", "js_bits": "warning"})
        self.assertIsNone(rows[0]["unseen_rate"])
        self.windows[0]["ndcg_at_10"] = .5
        self.assertFalse(self.review()["trigger"])
        self.windows.clear()
        self.assertEqual(self.review()["reason"], "no_windows")
        self.assertFalse(self.review()["trigger"])

    def test_zip_must_match_original_bytes_replay_and_closed_dates(self):
        self.handoff()
        self.options["distribution"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.review()
        self.handoff(replay="unrelated")
        with self.assertRaisesRegex(ValueError, "replay"):
            self.review()
        self.handoff()
        self.options["cutoff_utc"] = "2019-11-02T23:59:59Z"
        with self.assertRaisesRegex(ValueError, "interval"):
            self.review()

    def test_zip_rejects_missing_duplicate_and_invalid_metrics(self):
        for edit in (lambda rows: rows[:-1], lambda rows: rows + rows[:1],
                     lambda rows: [rows[0].replace("price", "unknown"), *rows[1:]],
                     lambda rows: [rows[0].replace("0.25", "nan"), *rows[1:]],
                     lambda rows: [rows[0].replace("0.05", "1.1"), *rows[1:]],
                     lambda rows: [*rows[:-1], rows[-1][:-1]],
                     lambda rows: [*rows[:-1], rows[-1] + ",extra"]):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.handoff(edit)
                self.review()
        self.handoff(last=3)
        with self.assertRaisesRegex(ValueError, "coverage"):
            self.review()

    def test_zip_cannot_replace_observations_with_control_table(self):
        path = self.root / "control-only.zip"
        with ZipFile(path, "w") as bundle:
            bundle.writestr("02_handoff/02-05.md", "실행 `example` · 11월 1~2일 UTC")
            bundle.writestr("02_handoff/02-controls.csv", "price,0.01,5,True")
        self.options["distribution"] = {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
        with self.assertRaisesRegex(ValueError, "02-drift"):
            self.review()

    def test_wrong_relation_late_labels_and_stale_window_do_not_trigger(self):
        original = self.windows[1]
        for update in (dict(retriever_version="different"), dict(available_at_utc="2019-11-03T00:01:00Z"),
                       dict(valid_purchase_requests=999, normal_requests=1000)):
            self.windows[1] = {**original, **update}
            self.assertFalse(self.review()["trigger"])
        self.windows[1] = original
        self.period[1] = self.options["cutoff_utc"] = "2019-11-04T00:00:00Z"
        self.assertEqual(self.review()["reason"], "missing_latest_window")

    def test_reject_partial_counts_foreign_execution_and_unapproved_single_window(self):
        original = self.windows[1]
        for update in (dict(normal_requests=999), dict(pending=False), dict(replay_run_id="other"),
                       dict(available_at_utc=self.windows[0]["start_utc"])):
            self.windows[1] = {**original, **update}
            with self.assertRaises(ValueError):
                self.review()
        self.windows[1] = original
        self.options["policy"]["consecutive"] = 1
        with self.assertRaises(ValueError):
            self.review()

    def test_only_closed_windows_known_at_the_decision_are_scored(self):
        self.options["cutoff_utc"] = self.windows[0]["end_utc"]
        self.assertEqual(self.review()["reason"], "await_next_window")
        self.assertIsNone(self.review()["distribution"])
        self.period[1] = "2019-12-02T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "December"):
            self.review()

    def test_reject_report_starting_before_november_even_with_only_november_scores(self):
        self.period[0] = "2019-10-31T23:59:59.999999Z"
        with self.assertRaisesRegex(ValueError, "November"):
            self.review()

    def test_final_november_window_ends_at_exclusive_december_boundary(self):
        end = "2019-12-01T00:00:00Z"
        self.period[1] = self.options["cutoff_utc"] = end
        for row, day, stop in zip(self.windows, (29, 30), ("2019-11-30T00:00:00Z", end)):
            row.update(start_utc=f"2019-11-{day}T00:00:00Z", end_utc=stop, available_at_utc=stop)
        self.assertTrue(self.review()["trigger"])
        self.windows[1]["available_at_utc"] = "2019-12-01T00:00:00.000001Z"
        self.assertFalse(self.review()["trigger"])
        self.period[1] = "2019-12-01T00:00:00.000001Z"
        with self.assertRaisesRegex(ValueError, "December"):
            self.review()
