import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from benchmark_audit import canonical_receipts


class KafkaMetadataAuditTests(unittest.TestCase):
    def setUp(self):
        self.raw = [{'value': json.dumps({'event_id': 'a'}), 'partition': 5, 'offset': 11142, 'broker_ms': 9000}]
        self.callbacks = [{'event_id': 'a', 'partition': 5, 'offset': 11142, 'broker_ms': 9000}]

    def test_missing_callback_offset_is_resolved_by_consumed_metadata(self):
        self.callbacks[0]['offset'] = None
        actual, audit = canonical_receipts(self.raw, self.callbacks)
        self.assertEqual(actual[0]['offset'], 11142)
        self.assertEqual(audit['callback_offset_missing'], 1)

    def test_conflicting_nonmissing_offset_fails(self):
        self.callbacks[0]['offset'] = 3
        with self.assertRaises(ValueError):canonical_receipts(self.raw, self.callbacks)

    def test_missing_event_cannot_be_concealed_by_offset_fallback(self):
        with self.assertRaises(ValueError):canonical_receipts(self.raw, [])

    def test_duplicate_source_or_callback_id_fails(self):
        with self.assertRaises(ValueError):canonical_receipts(self.raw * 2, self.callbacks)
        with self.assertRaises(ValueError):canonical_receipts(self.raw, self.callbacks * 2)

    def test_broker_time_uses_consumed_timestamp_and_exposes_callback_difference(self):
        self.callbacks[0]['broker_ms'] = 8000
        actual, audit = canonical_receipts(self.raw, self.callbacks)
        self.assertEqual(actual[0]['broker_ms'], 9000)
        self.assertEqual(audit['callback_timestamp_differences'], 1)


if __name__ == '__main__':unittest.main()
