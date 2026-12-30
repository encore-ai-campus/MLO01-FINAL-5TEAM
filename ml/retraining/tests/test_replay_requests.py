"""Offline replay exports. No model, network or training calls."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def stamp(time):
    return "2019-11-27T" + time + "Z"


def pin(path):
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


class WindowTests(unittest.TestCase):
    def test_three_periods(self):
        from ml.retraining.scheduled_replay import windows
        from ml.retraining.steps import recommendation_window, load_targets

        self.assertEqual(load_targets()["T-RET-07"]["demo_replay_hours"], 6)
        for hour in ("00", "06", "12"):
            cutoff = stamp(hour + ":00:00")
            ctx = dict(mode="demo", cutoff_utc=cutoff, model="rec_model")
            period = windows(cutoff)["rec_model"]
            start, end = recommendation_window(ctx, period)
            self.assertEqual((end - start).total_seconds(), 18 * 3600)
            self.assertEqual(period[1], f"2019-11-28T{hour}:00:00Z")

    def test_old_twelve_hour_manifest_rejected_at_each_cutoff(self):
        from datetime import timedelta
        from ml.retraining.steps import recommendation_window, utc

        for hour in ("00", "06", "12"):
            cutoff = stamp(hour + ":00:00")
            ctx = dict(mode="demo", cutoff_utc=cutoff, model="rec_model", trigger="scheduled")
            start = utc(cutoff) + timedelta(hours=6)
            for offset, width in ((0, 12), (0, 24), (1, 18), (-1, 18)):
                lo = start + timedelta(hours=offset)
                period = [lo.isoformat(), (lo + timedelta(hours=width)).isoformat()]
                with self.subTest(hour=hour, offset=offset, width=width), self.assertRaises(ValueError):
                    recommendation_window(ctx, period)

    def test_regular_cycle_outside_monthly_schedule(self):
        from ml.retraining.performance_start import TRIGGER
        from ml.retraining.steps import recommendation_window

        ctx = dict(mode="demo", model="rec_model", cutoff_utc=stamp("00:00:00"), trigger=TRIGGER)
        period = [stamp("06:00:00"), stamp("12:00:00")]
        start, end = recommendation_window(ctx, period)
        self.assertEqual((end - start).total_seconds(), 6 * 3600)
        with self.assertRaises(ValueError):
            recommendation_window(ctx, [period[0], "2019-11-28T00:00:00Z"])

    def test_regular_scheduled_and_pinned_windows_unchanged(self):
        from ml.retraining.scheduled_replay import windows
        from ml.retraining.steps import recommendation_window

        ctx = dict(mode="demo", model="rec_model", cutoff_utc=stamp("18:00:00"))
        period = windows(ctx["cutoff_utc"])["rec_model"]
        self.assertEqual(period, ["2019-11-28T00:00:00Z", "2019-11-28T06:00:00Z"])
        recommendation_window(ctx, period)
        pinned = [stamp("06:00:00"), stamp("18:00:00")]
        ctx.update(cutoff_utc=stamp("00:00:00"), evaluation_mode="fixed_official",
                   fixed_input_sha256="1" * 64, evaluation_period_utc=pinned)
        recommendation_window(ctx, pinned)
        with self.assertRaises(ValueError):
            recommendation_window(ctx, windows(ctx["cutoff_utc"])["rec_model"])

    def test_wrong_offset_or_old_width(self):
        from ml.retraining.steps import recommendation_window

        ctx = dict(mode="demo", model="rec_model", cutoff_utc=stamp("00:00:00"))
        for start, end in [("06", "12"), ("07", "19"), ("06", "19")]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                recommendation_window(ctx, [stamp(start + ":00:00"), stamp(end + ":00:00")])


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, ML_RETRAINING_OUTPUT_ROOT=str(self.directory),
                                    ML_CONVERSION_RUN_SPEC="", ML_RECOMMENDATION_INPUT_MANIFEST=""))
        self.run = "replay-one"
        self.output = self.directory / "pool"
        self.source = dict(replay_run_id=self.run, snapshot_id="snapshot",
                           relation_ready_at_utc="2019-11-01T00:00:00Z", purchase_exclusion_days=30)
        self.save("neighbors", {"11": [["22", 1.0]]})
        users = self.directory / "users.txt"
        users.write_bytes(b"1\n2\n")
        tier = dict(basis_points=200, users=2, user_list_sha256=pin(users)["sha256"])
        self.save("sample_manifest", dict(version="test", tiers=[dict(tier, users_file="users.txt")]))
        self.end = "2019-12-01T00:00:00Z"
        self.snapshot = dict(source="replay", replay_run_id=self.run, snapshot_id="snapshot",
                             sample=dict(tier, version="test"), complete_before_utc=self.end,
                             observation_start_utc="2019-11-01T00:00:00Z",
                             input_version="sequence-input-v1", label_version="purchase-label-v3")
        self.save("snapshot", self.snapshot)
        self.events = [self.event(1, "01:00:00", "view", 22), self.event(2, "01:00:59", "view", 11),
                       self.event(3, "01:01:00", "cart", 11), self.event(4, "01:01:00", "purchase", 22),
                       self.event(5, "04:00:00", "view", 33)]
        self.events[0]["event_time_utc"] = "2019-10-30T00:00:00Z"
        self.events[0]["session_id"] = "prior"
        self.events[-1]["session_id"] = "tail"
        self.visits = [self.visit("main", "01:00:59", "01:01:00", 3, True),
                       self.visit("tail", "04:00:00", "04:00:00", 1, False)]
        self.buys = [dict(replay_run_id=self.run, session_id="main", user_id="1",
                          event_id="e4", purchase_at_utc=stamp("01:01:00"))]

    def event(self, index, at, kind, product):
        return dict(event_id=f"e{index}", event_time_utc=stamp(at), source_file="events",
                    source_row=index, event_type=kind, product_id=str(product), user_id="1",
                    session_id="main", raw_session_id="raw", price=1.0)

    def visit(self, session, first, last, n, bought):
        return dict(session_id=session, user_id="1", replay_run_id=self.run, source="replay",
                    started_at_utc=stamp(first), last_event_at_utc=stamp(last), event_count=n,
                    replay_event_count=n, label_status="confirmed", has_late=False, purchased=bought,
                    complete_before_utc=self.end, confirmed_at_utc=stamp("01:31:01" if bought else "04:30:01"))

    def save(self, name, data):
        rows = isinstance(data, list)
        path = self.directory / (name + (".jsonl" if rows else ".json"))
        path.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in (data if rows else [data])))
        self.source[name] = pin(path)

    def generate(self):
        from ml.retraining.replay_requests import generate

        for name, data in (("events", self.events), ("sessions", self.visits), ("purchases", self.buys)):
            self.save(name, data)
        path = self.directory / "manifest.json"
        path.write_bytes(json.dumps(self.source).encode())
        return generate(pin(path), self.run, self.output)

    def test_exact_prefix_and_future_purchase(self):
        result = self.generate()
        path = self.output / "requests.review.jsonl"
        self.assertEqual(result["sha256"], pin(path)["sha256"])
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        self.assertEqual([r["visible_event_count"] for r in rows], [2, 3])
        self.assertEqual([r["eligible_purchase_ids"] for r in rows], [["22"], ["22"]])
        self.assertEqual(rows[0]["truth_final_at_utc"], stamp("01:31:01"))
        self.assertEqual(self.generate(), result)
        self.assertNotIn("split", rows[0])

    def test_future_only_catalog_item_excluded(self):
        self.events[0]["product_id"] = "11"
        self.assertEqual(self.generate()["with_truth"], 0)

    def test_recent_purchase_excluded(self):
        self.events[0]["event_type"] = "purchase"
        self.assertEqual(self.generate()["with_truth"], 0)

    def test_viewed_product_excluded_but_cart_eligible(self):
        self.events[1]["product_id"] = "22"
        self.assertEqual(self.generate()["with_truth"], 1)

    def test_unconfirmed_and_late_sessions_not_labeled(self):
        self.visits[0].update(label_status="excluded_late", has_late=True)
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.output.exists())

    def test_mixed_replay_or_changed_purchase(self):
        for column in ("replay_run_id", "event_id", "session_id"):
            old = self.buys[0][column]
            self.buys[0][column] = "other"
            with self.subTest(column=column), self.assertRaises(ValueError):
                self.generate()
            self.buys[0][column] = old

    def test_missing_truth_event(self):
        self.buys.clear()
        with self.assertRaises(ValueError):
            self.generate()

    def test_mixed_sessions(self):
        self.visits[0]["replay_run_id"] = "other"
        with self.assertRaises(ValueError):
            self.generate()

    def test_excludes_late_visit_before_request_selection(self):
        self.visits[0].update(label_status="excluded_late", has_late=True)
        with self.assertRaisesRegex(ValueError, "No confirmed recommendation requests"):
            self.generate()

    def test_disallows_confirmed_visit_marked_late(self):
        self.visits[0]["has_late"] = True
        with self.assertRaisesRegex(ValueError, "Unexpected session status"):
            self.generate()

    def test_premature_confirmation(self):
        self.visits[0]["confirmed_at_utc"] = stamp("01:31:00")
        with self.assertRaises(ValueError):
            self.generate()

    def test_foreign_event_source(self):
        self.events[2]["source"] = "web"
        with self.assertRaises(ValueError):
            self.generate()

    def test_unpublished_relation(self):
        self.source["relation_ready_at_utc"] = stamp("01:00:59")
        with self.assertRaises(ValueError):
            self.generate()

    def test_mixed_replay_event(self):
        self.events[1]["replay_run_id"] = "another"
        with self.assertRaises(ValueError):
            self.generate()

    def test_wrong_snapshot_id(self):
        self.source["snapshot_id"] = "another"
        with self.assertRaises(ValueError):
            self.generate()

    def test_outside_sample(self):
        self.events[1]["user_id"] = "3"
        with self.assertRaises(ValueError):
            self.generate()

    def test_unconfirmed_month_end(self):
        self.snapshot["complete_before_utc"] = stamp("12:00:00")
        self.save("snapshot", self.snapshot)
        with self.assertRaises(ValueError):
            self.generate()

    def test_same_second_in_wrong_order(self):
        self.events[2], self.events[3] = self.events[3], self.events[2]
        with self.assertRaises(ValueError):
            self.generate()

    def test_changed_input(self):
        self.source["neighbors"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.generate()

    def test_never_overwrite_output(self):
        self.generate()
        path = self.output / "requests.review.jsonl"
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.generate()
        self.assertEqual(path.read_bytes(), b"changed")
