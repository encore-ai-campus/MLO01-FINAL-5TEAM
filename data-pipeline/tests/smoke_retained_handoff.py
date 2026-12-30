"""Offline tests for retained Kafka offsets, executed with the consumer dependencies."""
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch, Mock

import live_decision as live


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.args = NS(run_id='test', topic='raw', refined_topic='clean', retention_ms=10800000,
                       handoff={'0': 104})
        self.raw = [self.record(n, t) for n, t in enumerate((0, 100, 14000000, 14000100), 100)]
        self.clean = [self.record(230 + 2 * i, 0, json.dumps(dict(run_id='test', origin_partition=0,
                      origin_offset=r.offset(), origin_broker_ms=r.timestamp()[1], event_id='e', status='accepted',
                      session_id='s'))) for i, r in enumerate(self.raw[1:])]
        self.owner = Mock()
        self.client = Mock()
        self.client.get_watermark_offsets.side_effect = [(100, 104), (230, 236)] * 2

    @staticmethod
    def record(n, stamp, payload=None):
        return NS(offset=lambda: n, timestamp=lambda: (2, stamp), partition=lambda: 0, value=lambda: payload)

    def restore(self, session='s'):
        def parsed(m, run):
            return NS(valid_time_ms=m.timestamp()[1], broker_ms=m.timestamp()[1], event={'event_id': 'e'})
        with patch.object(live, 'frozen_rows', side_effect=[self.raw, self.clean]), \
                patch.object(live, 'parse', side_effect=parsed), \
                patch.object(live, 'judge', return_value=NS(status='accepted', session_id=session)):
            return live.retained_handoff(self.client, self.args, 1, {}, self.owner)

    def test_physical_holes_and_expired_prefix(self):
        batch, _, ends, changes = self.restore()
        self.assertEqual((batch, ends), (104, {'0': 104}))
        p = Mock()
        live.commit((p, self.owner, NS(journal='journal'), []), changes, [batch, 0, ends])
        self.assertEqual([call.args[0] for call in p.produce.call_args_list], ['journal', 'journal'])

    def test_gap(self):
        del self.clean[1]
        with self.assertRaises(ValueError):
            self.restore()

    def test_duplicate(self):
        self.clean.insert(1, self.clean[0])
        with self.assertRaises(ValueError):
            self.restore()

    def test_unfinished(self):
        self.clean.pop()
        with self.assertRaises(ValueError):
            self.restore()

    def test_wrong_session(self):
        with self.assertRaises(ValueError):
            self.restore('other')

    def test_no_idle_interval(self):
        self.args.retention_ms = 20000000
        with self.assertRaises(ValueError):
            self.restore()

    def test_moving_boundary(self):
        self.client.get_watermark_offsets.side_effect = [(100, 104), (230, 236), (100, 105), (230, 236)]
        with self.assertRaises(ValueError):
            self.restore()

    def test_wrong_cursor(self):
        self.args.handoff = {'0': 105}
        with self.assertRaises(ValueError):
            self.restore()


if __name__ == '__main__':
    unittest.main()
