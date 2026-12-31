"""Only one live verification session may survive the last model switch."""
import io
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))


class SignalTest(unittest.TestCase):
    def test_only_final_personalized_success(self):
        from verification_session import completed

        event = dict(run_id='final', stage='post_switch_recommendation', status='pass',
                     is_fallback=False, returned=3, request_id='id')
        for diff in [dict(run_id='early'), dict(status='failed'), dict(is_fallback=True),
                     dict(stage='input_definition'), dict(returned=0)]:
            self.assertFalse(completed('ML_SERVICE_CHECK ' + json.dumps(event | diff), 'final'))
        self.assertFalse(completed('ML_SERVICE_CHECK {', 'final'))
        self.assertTrue(completed('ML_SERVICE_CHECK ' + json.dumps(event), 'final'))


@unittest.skipUnless(os.getenv('DATA01_TEST_REDIS_URL'), 'Dedicated Redis required')
class GuardTest(unittest.TestCase):
    def setUp(self):
        from redis import Redis
        self.db = Redis.from_url(os.environ['DATA01_TEST_REDIS_URL'], db=1,
                                 decode_responses=True)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.connection_pool.connection_kwargs['db'], 1)
        self.db.flushdb()
        self.db.hset('data06:live:session_gc_applied', '0', 5)
        for name in ['one', 'two']:
            key = 'rec:feat:session:' + name
            current = 'rec:feat:current_session:web-' + name
            self.db.hset(key, mapping={'run_id': 'live', 'features': '{}'})
            self.db.hset(current, 'session_id', name)
            self.db.zadd('data06:live:session_gc', {json.dumps([name, 'web-' + name], separators=(',', ':')): 1})
            for suffix in [':actions', ':recent', ':events']:
                self.db.rpush(key + suffix, 'x')
                self.db.expire(key + suffix, 60)
            self.db.expire(key, 60)
            self.db.expire(current, 60)

    def test_isolation_retry_release(self):
        from verification_session import protect, watch
        from session_lifecycle import cleanup_sessions
        boundary = dict(cutoff_ms=2, origin_end_offsets={'0': 5})
        args = (self.db, 'live', 'web-one', 'final', 3600)
        protect(*args)
        protect(*args)
        with self.assertRaises(ValueError):
            protect(self.db, 'live', 'web-two', 'final', 3600)
        self.assertEqual(cleanup_sessions(self.db, 'live', boundary), 1)
        self.assertFalse(self.db.exists('rec:feat:session:two'))
        key = 'rec:feat:session:one'
        for suffix in ['', ':actions', ':recent', ':events']:
            self.assertGreater(self.db.ttl(key + suffix), 3500)
        self.assertGreater(self.db.ttl('rec:feat:current_session:web-one'), 3500)
        record = dict(stage='post_switch_recommendation', run_id='final', status='pass',
                      returned=1, request_id='ok', is_fallback=False)
        stream = io.StringIO('ML_SERVICE_CHECK ' + json.dumps(record))
        self.assertTrue(watch(self.db, 'live', 'final', stream))
        self.assertTrue(0 < self.db.ttl(key) <= 60)
        self.assertEqual(cleanup_sessions(self.db, 'live', boundary), 1)

    def test_no_retarget_or_stale_release(self):
        from verification_session import protect, release
        with self.assertRaises(ValueError):
            protect(self.db, 'wrong', 'web-one', 'final', 3600)
        protect(self.db, 'live', 'web-one', 'final', 3600)
        self.assertFalse(release(self.db, 'live', 'early'))
        pointer = 'rec:feat:current_session:web-one'
        self.db.hset(pointer, 'session_id', 'new')
        self.db.expire(pointer, 500)
        self.assertTrue(release(self.db, 'live', 'final'))
        self.assertGreater(self.db.ttl(pointer), 490)
        self.assertFalse(release(self.db, 'live', 'final'))

