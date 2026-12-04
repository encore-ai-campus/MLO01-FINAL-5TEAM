"""Event-time session deletion and cross-month/ordering boundary regressions."""
import json
import os
import sys
import unittest
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06')]
from session_lifecycle import GAP_MS, applied_boundary, batch_boundary, cleanup_sessions, retain_sessions
from tests import test_online_state_contract as fixture
event, RUN = fixture.event, fixture.RUN
from refined import REDIS_APPLY, apply_redis_pipeline, record_session_positions, next_user_state
from recent_actions import session_id_after


class PersistedBatchBoundaryTests(unittest.TestCase):
    def test_cutoff_uses_previous_batch_watermark_and_exact_original_offsets(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory)
            (checkpoint / 'offsets').mkdir()
            offset = 9007199254740993
            (checkpoint / 'offsets/7').write_text('v1\n' + json.dumps({'batchWatermarkMs': 123456789}) + '\n' +
                json.dumps({'behavior': {'0': offset, '1': 0}}), encoding='utf-8')
            self.assertEqual(batch_boundary(None, checkpoint, 7, 'behavior', 60),
                {'cutoff_ms': 123396789, 'origin_end_offsets': {'0': offset, '1': 0}})

    def test_missing_persisted_boundary_is_not_inferred_from_current_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                batch_boundary(None, Path(directory), 0, 'behavior', 60)


@unittest.skipUnless(os.getenv('DATA01_TEST_REDIS_URL'), 'Dedicated Redis required')
class SessionLifecycleTests(unittest.TestCase):
    setUp = fixture.OnlineStateContractTests.setUp
    write = fixture.OnlineStateContractTests.write

    def retained(self, row):
        self.write([row])
        retain_sessions(self.client, RUN, [row])
        return 'rec:feat:session:' + row.session_id

    def boundary(self, row, cutoff):
        return {'cutoff_ms': cutoff, 'origin_end_offsets': {'0': row.origin_offset + 1, '1': 1}}

    def test_exact_cutoff_and_lagging_partition_retain_then_delete(self):
        row = event(1)
        key = self.retained(row)
        last = int(datetime.fromisoformat(row.event_time).timestamp() * 1000)
        applied_boundary(self.client, RUN, [{'origin_partition': 0, 'origin_offset': 1}])
        self.assertEqual(cleanup_sessions(self.client, RUN, self.boundary(row, last + GAP_MS + 1)), 0)
        self.assertTrue(self.client.exists(key))
        applied_boundary(self.client, RUN, [{'origin_partition': 1, 'origin_offset': 0}])
        self.assertEqual(cleanup_sessions(self.client, RUN, self.boundary(row, last + GAP_MS)), 0)
        self.assertEqual(cleanup_sessions(self.client, RUN, self.boundary(row, last + GAP_MS + 1)), 1)
        self.assertFalse(self.client.exists(key, key + ':actions', key + ':events', key + ':recent'))

    def test_old_session_cleanup_does_not_delete_new_pointer(self):
        old, new = event(1), event(2, seconds=1802, session='web:second')
        key = self.retained(old)
        self.retained(new)
        self.assertTrue(self.client.exists(key))  # New visit alone is not permission to delete old visit.
        applied_boundary(self.client, RUN, [{'origin_partition': 0, 'origin_offset': 2}])
        cutoff = int(datetime.fromisoformat(old.event_time).timestamp() * 1000) + GAP_MS + 1
        self.assertEqual(cleanup_sessions(self.client, RUN, {'cutoff_ms': cutoff, 'origin_end_offsets': {'0': 3}}), 1)
        self.assertEqual(self.client.hget('rec:feat:current_session:web-contract', 'session_id'), 'web:second')

    def test_open_session_has_positive_safety_ttl_without_early_gc(self):
        row = event(1)
        key = self.retained(row)
        self.assertGreater(self.client.ttl(key), 0)
        self.assertGreater(self.client.ttl(key + ':events'), 0)
        self.assertGreater(self.client.ttl('rec:feat:current_session:web-contract'), 0)
        self.assertEqual(cleanup_sessions(self.client, RUN, None), 0)

    def test_month_boundary_exact_thirty_minutes_same_visit(self):
        first = event(1, session='month:first')
        first.event_time = '2019-10-31T23:45:00+00:00'
        second = event(2, session='month:first')
        second.event_time = '2019-11-01T00:15:00+00:00'
        self.retained(first); self.retained(second)
        history = json.loads(self.client.lindex('rec:feat:session:month:first:events', -1))
        self.assertEqual(history['session_id'], 'month:first')
        self.assertEqual(self.client.llen('rec:feat:session:month:first:events'), 2)
        at = int(datetime.fromisoformat(first.event_time).timestamp() * 1000)
        self.assertEqual(session_id_after('month:first', at, 'later', at + GAP_MS), 'month:first')
        self.assertEqual(session_id_after('month:first', at, 'later', at + GAP_MS + 1), 'later')

    def test_same_timestamp_repeats_preserve_original_position(self):
        rows = [event(i, seconds=1) for i in (1, 2, 3)]
        self.write(rows)
        self.assertEqual([json.loads(x)['event_id'] for x in self.client.lrange('rec:feat:session:web:first:events', 0, -1)],
                         [row.event_id for row in rows])
        self.assertEqual(self.write(rows), (0, 3))

    def test_restart_progress_never_regresses_and_missing_key_is_not_success(self):
        applied_boundary(self.client, RUN, [{'origin_partition': 0, 'origin_offset': 9007199254740993}])
        applied_boundary(self.client, RUN, [{'origin_partition': 0, 'origin_offset': 2}])
        self.assertEqual(self.client.hget(f'data06:{RUN}:session_gc_applied', '0'), '9007199254740994')
        row = event(1)
        self.retained(row)
        self.assertEqual(cleanup_sessions(self.client, RUN, {'cutoff_ms': 2**62, 'origin_end_offsets': {'1': 1}}), 0)

    def test_retry_after_cleanup_before_kafka_commit_does_not_leave_stale_pointer(self):
        row = event(1)
        self.retained(row)
        boundary = {'cutoff_ms': 2**62, 'origin_end_offsets': {'0': 2}}
        applied_boundary(self.client, RUN, [{'origin_partition': 0, 'origin_offset': 1}])
        self.assertEqual(cleanup_sessions(self.client, RUN, boundary), 1)
        self.assertEqual(self.write([row]), (0, 1))
        retain_sessions(self.client, RUN, [row])
        cleanup_sessions(self.client, RUN, boundary)
        self.assertFalse(self.client.exists('rec:feat:current_session:web-contract'))
        self.assertFalse(self.client.exists('rec:feat:session:web:first'))


if __name__ == '__main__':
    unittest.main()
