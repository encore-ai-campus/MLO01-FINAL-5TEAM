"""Integration with the common schema and synthetic server evidence."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from unittest import TestCase
from unittest.mock import patch

from ml.llm.tests import day_retry_checks, home_chat_checks, test_day_recovery


class ResumeChecks(TestCase):
    def setUp(self):
        case = day_retry_checks.RetryChecks()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.w, self.fixture, self.publish = case.w, case.case, case.publish
        self.root = case.base
        self.rows = self.fixture.rows[:3]
        self.failed = self.root / "failed"
        self.replies = [json.dumps(home_chat_checks.response(t, str(i)))
                        for i, t in enumerate(self.fixture.chat.data.good[:3])]
        for p in (patch.object(self.w, "load_plan", return_value=self.fixture.chat.plan),
                  patch.dict(os.environ, ML_HOME_VERSION_SHA256="a" * 64, ML_HOME_VERSION_FILE=__file__)):
            p.start()
            self.addCleanup(p.stop)
        self.args = self.fixture.source, self.rows, self.fixture.sources, self.publish
        p = patch.object(self.w, "complete", side_effect=[self.replies[0], TimeoutError()])
        self.live = p.start()
        self.addCleanup(p.stop)
        with self.assertRaises(TimeoutError):
            self.w.run_day(*self.args, self.failed)
        self.live.reset_mock(side_effect=True)
        self.live.side_effect = [self.replies[1], self.replies[2]]

    def review(self, outcome="not_processed", response=None):
        from ml.llm.day_recovery import Recovery
        raw = (self.failed / "receipt.json").read_bytes()
        event = json.loads(raw)["calls"][-1]
        proof = test_day_recovery.approval(raw, event, outcome, response)
        return Recovery(self.failed, self.root / "retry", proof, sha256(proof).hexdigest(), response)

    def test_retry_only_confirmed_unprocessed_and_remaining_rows(self):
        result = self.w.resume_day(*self.args, self.review())
        self.assertEqual(result["receipt"]["passed"], 3)
        self.assertEqual(len(result["calls"]), 2)
        repeat = self.w.run_day(*self.args, self.root / "repeat")
        self.assertFalse(repeat["receipt"]["published"])
        self.assertEqual(self.live.call_count, 2)

    def test_server_response_recovered_only_sends_tail(self):
        self.live.side_effect = [self.replies[2]]
        result = self.w.resume_day(*self.args, self.review("response_recovered", self.replies[1].encode()))
        self.assertEqual(result["receipt"]["passed"], 3)
        self.live.assert_called_once()

    def test_ordinary_retry_is_still_blocked(self):
        self.review()
        with self.assertRaises(RuntimeError):
            self.w.run_day(*self.args, self.root / "ordinary")
        self.live.assert_not_called()

    def test_changed_evidence_never_calls(self):
        review = self.review()
        self.rows.reverse()
        with self.assertRaises((ValueError, RuntimeError)):
            self.w.resume_day(*self.args, review)
        self.live.assert_not_called()

    def test_pending_with_published_day_is_held(self):
        self.publish.edition.return_value = "c" * 64
        with self.assertRaises(RuntimeError):
            self.w.resume_day(*self.args, self.review())
        self.live.assert_not_called()

    def test_timeout_on_resume_does_not_open_another_attempt(self):
        review = self.review()
        self.live.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.w.resume_day(*self.args, review)
        with self.assertRaises(RuntimeError):
            self.w.resume_day(*self.args, replace(review, directory=self.root / "again"))
        self.live.assert_called_once()

    def test_unknown_review_preserves_the_unused_claim(self):
        with self.assertRaises(ValueError):
            self.w.resume_day(*self.args, self.review("unknown"))
        self.live.assert_not_called()
        self.w.resume_day(*self.args, replace(self.review(), directory=self.root / "approved"))
        self.assertEqual(self.live.call_count, 2)

    def test_damaged_checkpoint_is_not_replayed(self):
        review = self.review()
        (self.failed / "responses.jsonl").write_bytes(b"bad")
        with self.assertRaises((ValueError, RuntimeError)):
            self.w.resume_day(*self.args, review)
        self.live.assert_not_called()

    def test_wrong_approval_cannot_authorize_a_different_timeout(self):
        review = self.review()
        proof = json.loads(review.approval)
        proof["request_id"] = "0" * 32
        wrong = json.dumps(proof).encode()
        with self.assertRaises(ValueError):
            self.w.resume_day(*self.args, replace(review, approval=wrong, approved_sha256=sha256(wrong).hexdigest()))
        self.live.assert_not_called()

    def test_mismatched_recovered_body_never_sends_tail(self):
        review = self.review("response_recovered", self.replies[1].encode())
        with self.assertRaises(ValueError):
            self.w.resume_day(*self.args, replace(review, response=self.replies[0].encode()))
        self.live.assert_not_called()

    def test_repeated_response_identifier_stops_before_tail(self):
        review = self.review("response_recovered", self.replies[0].encode())
        with self.assertRaises(ValueError):
            self.w.resume_day(*self.args, review)
        self.live.assert_not_called()

    def test_competing_recovery_cannot_issue_a_second_request(self):
        review = self.review()
        def race(*args, **kwargs):
            if self.live.call_count == 1:
                with self.assertRaises(RuntimeError):
                    self.w.resume_day(*self.args, replace(review, directory=self.root / "racer"))
            return self.replies[self.live.call_count]
        self.live.side_effect = race
        result = self.w.resume_day(*self.args, review)
        self.assertEqual(result["receipt"]["passed"], 3)
        self.assertEqual(self.live.call_count, 2)

    def test_publication_appearing_during_reservation_aborts_recovery(self):
        self.publish.edition.side_effect = [None, "a" * 64]
        with self.assertRaises(RuntimeError):
            self.w.resume_day(*self.args, self.review())
        self.live.assert_not_called()

    def test_recovery_after_changed_model_pin_is_blocked(self):
        with patch.dict(os.environ, ML_HOME_VERSION_SHA256="c" * 64), self.assertRaises(RuntimeError):
            self.w.resume_day(*self.args, self.review())
        self.live.assert_not_called()

    def test_different_attempt_parent_is_refused(self):
        review = self.review()
        parent = self.root / "different"
        parent.mkdir()
        with self.assertRaises(ValueError):
            self.w.resume_day(*self.args, replace(review, directory=parent / "retry"))
        self.live.assert_not_called()

    def test_legacy_failure_without_timeout_marker_stays_on_hold(self):
        review = self.review()
        marker, = self.root.glob(".home-*/timeout.json")
        marker.rename(marker.with_suffix(".absent"))
        with self.assertRaises(FileNotFoundError):
            self.w.resume_day(*self.args, review)
        self.live.assert_not_called()

    def test_receipt_changed_after_approval_is_blocked(self):
        review = self.review()
        original = self.failed / "receipt.json"
        original.write_bytes(original.read_bytes() + b" ")
        with self.assertRaises(RuntimeError):
            self.w.resume_day(*self.args, review)
        self.live.assert_not_called()
