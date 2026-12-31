"""No network or model calls. Only an independently pinned decision may resume a timeout."""
from hashlib import sha256
import json
from pathlib import Path
from unittest import TestCase


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def approval(receipt, event, outcome, response=None):
    return encoded(dict(receipt_sha256=sha256(receipt).hexdigest(), request_id=event["request_id"],
                        request_sha256=event["request_sha256"], outcome=outcome, reviewer="test-reviewer",
                        evidence_ref="test-log-17", response_sha256=sha256(response).hexdigest() if response else None))


class DecisionChecks(TestCase):
    def decision(self, outcome, body=None, **changes):
        from ml.llm.day_recovery import Recovery
        event = dict(request_id="1" * 32, request_sha256="2" * 64)
        proof = approval(b"test", event, outcome, body)
        data = dict(failed=Path("a"), directory=Path("b"), approval=proof,
                    approved_sha256=sha256(proof).hexdigest(), response=body)
        return Recovery(**(data | changes)).verify(b"test", event)

    def test_known_unprocessed_allows_one_send(self):
        self.assertIsNone(self.decision("not_processed"))

    def test_processed_requires_the_exact_response(self):
        self.assertEqual(self.decision("response_recovered", b"packet"), "packet")

    def test_processed_without_body_cannot_be_resent(self):
        with self.assertRaises(ValueError):
            self.decision("response_recovered")

    def test_unknown_status_is_not_a_negative_acknowledgement(self):
        with self.assertRaises(ValueError):
            self.decision("unknown")

    def test_unpinned_review_is_rejected(self):
        with self.assertRaises(ValueError):
            self.decision("not_processed", approved_sha256="4" * 64)

    def test_conflicting_response_is_rejected(self):
        with self.assertRaises(ValueError):
            self.decision("not_processed", b"packet")
