"""Audit source redelivery, missing positions, and the completed VM evidence."""
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'experiments/day_trial_recovery'
EVIDENCE = ROOT / 'docs/week3-01-day-recovery-final-20261204'


def load(name):
    spec = importlib.util.spec_from_file_location('day_trial_' + name, TOOLS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


receipts = load('recovery_receipts')
decisions = load('recovery_decisions')


class RecoveryAuditTests(unittest.TestCase):
    def source(self, event_id='event-a', offset=0, timestamp=10):
        return {'value': json.dumps({'event_id': event_id}), 'partition': 0,
                'offset': offset, 'broker_ms': timestamp}

    def callback(self, event_id='event-a', offset=0, timestamp=10):
        return {'event_id': event_id, 'partition': 0, 'offset': offset, 'broker_ms': timestamp}

    def test_actual_retransmission_keeps_both_kafka_positions(self):
        snapshot = json.loads((EVIDENCE / 'before-recovery-kafka-snapshot.json').read_text(encoding='utf-8'))
        example = snapshot['duplicate_examples'][0]
        first, extra = example['first'], example['extra']
        source = [{**row, 'value': json.dumps({'event_id': row['event_id']})} for row in (first, extra)]
        rows, audit = receipts.canonical_receipts(source, [first])
        self.assertEqual(len(rows), 2)
        self.assertEqual(audit['unique_source_event_ids'], 1)
        self.assertEqual(audit['duplicate_source_deliveries'], 1)

    def test_missing_source_and_contradicting_callback_are_rejected(self):
        source = [self.source()]
        for callback in ([], [self.callback(offset=99)], [self.callback(event_id='unknown')],
                         [self.callback(), self.callback()]):
            with self.subTest(callback=callback), self.assertRaises(ValueError):
                receipts.canonical_receipts(source, callback)

    def test_same_physical_location_cannot_be_stored_twice(self):
        with self.assertRaisesRegex(ValueError, 'physical Kafka position'):
            receipts.canonical_receipts([self.source(), self.source()], [self.callback()])

    def test_broker_timestamp_difference_is_reported(self):
        _, audit = receipts.canonical_receipts([self.source()], [self.callback(timestamp=11)])
        self.assertEqual(audit['callback_timestamp_differences'], 1)

    def test_source_projection_handles_out_of_order_duplicate_evidence(self):
        rows = [{'event_id': 'a', 'judge_result': 'duplicate'},
                {'event_id': 'a', 'judge_result': 'passed', 'session_id': 'session-a'},
                {'event_id': 'b', 'judge_result': 'late'}]
        result = decisions.unique_source_decisions(rows)
        self.assertEqual([r['judge_result'] for r in result], ['passed', 'late'])
        self.assertEqual(len(rows), 3)  # Physical evidence remains available.

    def test_two_nonduplicate_decisions_for_one_id_are_not_hidden(self):
        for statuses in [('passed', 'passed'), ('passed', 'late')]:
            with self.subTest(statuses=statuses), self.assertRaises(ValueError):
                decisions.unique_source_decisions([{'event_id': 'a', 'judge_result': s} for s in statuses])


class FrozenEvidenceTests(unittest.TestCase):
    def test_all_deployed_tool_bytes_match_vm_manifest(self):
        manifest = json.loads((TOOLS / 'source-sha256.json').read_text(encoding='utf-8'))
        self.assertEqual(len(manifest), 9)
        for filename, expected in manifest.items():
            with self.subTest(filename=filename):
                self.assertEqual(hashlib.sha256((TOOLS / filename).read_bytes()).hexdigest(), expected)

    def test_completed_evidence_does_not_claim_latency_goal_pass(self):
        report = json.loads((EVIDENCE / 'report.json').read_text(encoding='utf-8'))
        self.assertTrue(report['trial_complete'])
        self.assertTrue(report['all_integrity_checks_passed'])
        self.assertFalse(report['all_latency_targets_passed'])
        self.assertEqual(set(report['conditions']), {'asap', '500ms', '1s'})
        for label, case in report['conditions'].items():
            with self.subTest(label=label):
                self.assertFalse(case['normal_comparison_qualified'])
                self.assertEqual(case['measured_events'], 119424)
                integrity = case['integrity']
                for metric in ('redis_missing', 'redis_duplicate_applications',
                               'delta_missing', 'delta_duplicate_positions', 'per_event_feature_differences'):
                    self.assertEqual(integrity[metric], 0)
                self.assertEqual(integrity['feature_history_rows'], case['applied_measured_events'] + 20)
                self.assertEqual(integrity['raw_rows'], 119444 + integrity.get('source_duplicate_deliveries', 0))


if __name__ == '__main__':
    unittest.main()
