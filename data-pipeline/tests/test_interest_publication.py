import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'data06'), str(ROOT.parent)]
from redis import Redis
from online_features.daily_interest import publish, PUBLISH

AT = datetime(2019, 11, 18, tzinfo=timezone.utc)


def rows():
    return [Row(user_id='7', items=[Row(product_id='100', parts=[Row(owner='open', views=2,
        carts=1, last=Row(at=AT-timedelta(minutes=1), partition=0, offset=1, event_type='cart'))])])]


@unittest.skipUnless(os.getenv('DATA04_TEST_REDIS_URL'), 'Provide a dedicated disposable Redis')
class InterestPublicationTests(unittest.TestCase):
    def setUp(self):
        self.redis = Redis.from_url(os.environ['DATA04_TEST_REDIS_URL'], decode_responses=True, db=15)
        self.redis.flushdb()  # Only the dedicated test server's DB15.
        self.addCleanup(self.redis.close)
        self.redis.hset('rec:clock:test', 'replay_time_utc', (AT+timedelta(days=5)).isoformat())

    def generations(self):
        return json.loads(self.redis.get('rec:feat:user:7:interest7d'))['1']

    def send(self, days):
        return publish(self.redis, rows(), cutoff=AT+timedelta(days=days), definition_version='1', run_id='test')

    def test_four_publications_keep_two_at_every_user_write(self):
        observed = []
        original = self.redis.pipeline
        def pipeline(*args, **kwargs):
            pipe = original(*args, **kwargs)
            execute = pipe.execute
            def checked(*args, **kwargs):
                result = execute(*args, **kwargs)
                if self.redis.exists('rec:feat:user:7:interest7d'):
                    count = len(self.generations()); observed.append(count); self.assertLessEqual(count, 2)
                return result
            pipe.execute = checked
            return pipe
        with patch.object(self.redis, 'pipeline', side_effect=pipeline):
            for day in range(4):
                self.assertTrue(self.send(day))
        self.assertEqual(len(self.generations()), 2)
        self.assertTrue(observed)

    def test_failed_publish_keeps_visible_generation_then_retries(self):
        self.send(0)
        generation = self.redis.hget('rec:feat:interest:v1', '_generation')
        original_eval = self.redis.eval
        def fail(script, *args):
            if script == PUBLISH:
                raise RuntimeError('injected before pointer publication')
            return original_eval(script, *args)
        with patch.object(self.redis, 'eval', side_effect=fail), self.assertRaises(RuntimeError):
            self.send(1)
        self.assertEqual(self.redis.hget('rec:feat:interest:v1', '_generation'), generation)
        self.assertIn(generation, self.generations())
        self.assertLessEqual(len(self.generations()), 2)
        self.assertTrue(self.send(1))
        self.assertLessEqual(len(self.generations()), 2)
        self.assertFalse(self.send(1))

    def test_legacy_third_slot_for_absent_user_is_removed(self):
        self.send(0)
        current = self.redis.hget('rec:feat:interest:v1', '_generation')
        self.redis.set('rec:feat:user:absent:interest7d', json.dumps({'1': {current: [], 'orphan': [], 'older': []}}), ex=100)
        self.send(1)
        slots = json.loads(self.redis.get('rec:feat:user:absent:interest7d'))['1']
        self.assertEqual(list(slots), [current])
        self.assertGreater(self.redis.ttl('rec:feat:user:absent:interest7d'), 0)


if __name__ == '__main__':
    unittest.main()
