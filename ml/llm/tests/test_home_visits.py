"""Synthetic wall-clock observations. No browser or service calls."""
import unittest


class HomeVisitChecks(unittest.TestCase):
    def setUp(self):
        from ml.llm.home_visits import audit_visits

        self.audit = audit_visits
        self.job = dict(batch_id="b", replay_run_id="r", start="2026-01-01T10:00:00Z",
                        end="2026-01-01T11:00:00Z")
        self.starts = [dict(visit_id=str(i), started_at=self.job["start"]) for i in range(20)]
        self.views = [dict(visit_id=str(i), outcome="shown", elapsed_ms=2500) for i in range(20)]

    def check(self):
        return self.audit(self.job, self.starts, self.views)

    def test_match_by_id_and_count_timeout_at_boundary(self):
        self.views[0].update(outcome="timeout", elapsed_ms=None)
        self.views.reverse()
        result = self.check()
        self.assertEqual(result["p95_ms"], 2500)
        self.assertTrue(result["within_target"])
        self.assertEqual(result["over_2500_ms"], 1)
        self.assertEqual(result["batch_id"], "b")

    def test_failure_visit_cannot_be_lost(self):
        for kind in ("timeout", "hidden", "previous_only"):
            self.views[0].update(outcome=kind, elapsed_ms=None)
            self.views[1]["elapsed_ms"] = 2501
            result = self.check()
            self.assertEqual(result[kind + ("s" if kind == "timeout" else "")], 1)
            self.assertFalse(result["within_target"])
            self.assertIsNone(result["p95_ms"])

    def test_visit_at_end_is_outside(self):
        self.starts[2]["started_at"] = self.job["end"]
        with self.assertRaises(ValueError):
            self.check()

    def test_duplicate_and_missing_visits_cannot_cancel_out(self):
        with self.assertRaises(ValueError):
            self.audit(self.job, self.starts, self.views[:-1] + self.views[:1])
        with self.assertRaises(ValueError):
            self.audit(self.job, self.starts[:-1] + self.starts[:1], self.views)

    def test_mismatched_capture_cannot_reuse_same_visit_ids(self):
        from ml.llm.home_visits import audit_captures

        identity = dict(batch_id="b", replay_run_id="r")
        for changed in (dict(batch_id="wrong"), dict(replay_run_id="other")):
            with self.assertRaises(ValueError):
                audit_captures(self.job, dict(identity, rows=self.starts),
                               dict(identity, rows=self.views) | changed)

    def test_no_sample_or_unknown_visit_is_not_success(self):
        with self.assertRaises(ValueError):
            self.audit(self.job, [], [])
        self.views[-1]["visit_id"] = "orphan"
        with self.assertRaises(ValueError):
            self.check()

    def test_bad_clock_or_failure_with_visible_time_rejected(self):
        self.views[0]["outcome"] = "hidden"
        with self.assertRaises(ValueError):
            self.check()
        self.views[0]["elapsed_ms"] = None
        self.job["start"] = "2026-01-01T10:00:00"
        with self.assertRaises(ValueError):
            self.check()
