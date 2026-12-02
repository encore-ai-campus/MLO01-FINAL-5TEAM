"""Keep pre-replay session history in recovered purchase-prediction inputs."""
import sys
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace as Row

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06')]
from recover_redis import regenerate_prediction_requests
from spark_decision import ActionDecisions


class RecoverySeedContractTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        def publish(run, event, session, actions):
            self.sent.append((event.event_id, session, actions))
            return True
        self.publisher = Row(publish=publish)
        self.seed = {'42': {'features': {'session_start_event_id': 'oct:0'},
            'session_purchased': False, 'history': [
                {'event_id': f'oct:{i}', 'product_id': '100', 'event_type': 'view',
                 'event_seq': i, 'event_time': f'2019-10-31T23:59:0{i}Z',
                 'session_start_event_id': 'oct:0'} for i in (0, 1)]}}

    def row(self, offset, session='oct:0', kind='view'):
        return Row(event_id=f'nov:{offset}', product_id='100', event_type=kind, sequence=offset+1,
                   event_time=f'2019-11-01T00:00:0{offset}Z', session_id=session,
                   refined_partition=0, refined_offset=offset)

    def test_initial_session_prefix_is_kept(self):
        count = regenerate_prediction_requests([self.row(0)], 'run', {'0': 0}, self.publisher, self.seed)
        self.assertEqual(count, 1)
        self.assertEqual([item['event_id'] for item in self.sent[0][2]], ['oct:0', 'oct:1', 'nov:0'])
        self.assertEqual(self.sent[0][2][-1]['seq'], 3)

    def test_completed_prefix_affects_input_but_is_not_republished(self):
        count = regenerate_prediction_requests([self.row(0), self.row(1)], 'run', {'0': 1}, self.publisher, self.seed)
        self.assertEqual(count, 1)
        self.assertEqual(self.sent[0][0], 'nov:1')
        self.assertEqual(len(self.sent[0][2]), 4)

    def test_purchase_before_replay_stops_prediction_in_the_same_session(self):
        self.seed['42']['session_purchased'] = True
        self.assertEqual(regenerate_prediction_requests([self.row(0)], 'run', {'0': 0},
                                                        self.publisher, self.seed), 0)
        self.assertEqual(self.sent, [])

    def test_new_visit_does_not_inherit_previous_visit_actions(self):
        regenerate_prediction_requests([self.row(0, 'new-visit')], 'run', {'0': 0}, self.publisher, self.seed)
        self.assertEqual([item['event_id'] for item in self.sent[0][2]], ['nov:0'])
        self.assertEqual(self.sent[0][2][0]['seq'], 1)

    def test_spark_initial_state_has_no_invented_kafka_position(self):
        captured = []
        processor = ActionDecisions(60000, 10800000)
        processor.last_order = Row(update=captured.append)
        processor.handleInitialState(('key',), Row(event_ms=123, source='oct', seq=7, session_id='oct:0'), None)
        self.assertEqual(captured, [(123, 'oct', 7, -1, -1, 'oct:0')])

    def test_incomplete_bootstrap_blocks_decision_start(self):
        from refined import spark_decision_worker
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'bootstrap_history').mkdir()
            with self.assertRaisesRegex(ValueError, 'Bootstrap is incomplete'):
                spark_decision_worker(None, None, root)
            self.assertFalse((root / 'decision-spark-contract.json').exists())


if __name__ == '__main__': unittest.main(verbosity=2)
