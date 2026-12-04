"""Safety TTL is bounded, renewed atomically, and independent of session GC."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06')]
from session_lifecycle import retain_sessions, session_safety_ttl
from recent_actions import restore_session_lists, serving_requests


class SafetyConfigurationTests(unittest.TestCase):
    def test_default_is_two_replay_days_with_hour_floor(self):
        with patch.dict(os.environ, {'DATA06_REPLAY_SPEED': ''}):
            self.assertEqual(session_safety_ttl(SimpleNamespace()), 172800)
            self.assertEqual(session_safety_ttl(SimpleNamespace(replay_speed=10)), 17280)
            self.assertEqual(session_safety_ttl(SimpleNamespace(replay_speed=100)), 3600)
            self.assertEqual(session_safety_ttl(SimpleNamespace(live_action_clock=True, replay_speed=10)), 172800)
            self.assertEqual(session_safety_ttl(SimpleNamespace(session_safety_ttl_seconds=3600)), 3600)
        with patch.dict(os.environ, {'DATA06_REPLAY_SPEED': '10'}):
            self.assertEqual(session_safety_ttl(SimpleNamespace()), 17280)

    def test_bad_values_fail_before_starting(self):
        for value in (0, 300, 3599, True, 3600.0):
            with self.assertRaises(ValueError):
                session_safety_ttl(SimpleNamespace(session_safety_ttl_seconds=value))
        for value in (0, -1, float('inf'), float('nan')):
            with self.assertRaises(ValueError):
                session_safety_ttl(SimpleNamespace(replay_speed=value))

    def test_disabled_prediction_uses_same_policy(self):
        self.assertEqual(serving_requests(SimpleNamespace(prediction_topic=None, replay_speed=10)).ttl, 17280)


@unittest.skipUnless(os.getenv('DATA01_TEST_REDIS_URL'), 'Dedicated disposable Redis required')
class ActualSafetyTTLTests(unittest.TestCase):
    def setUp(self):
        global fixture, REDIS_APPLY, apply_redis_pipeline
        from refined import REDIS_APPLY, apply_redis_pipeline
        from tests import test_online_state_contract as fixture
        fixture.OnlineStateContractTests.setUp(self)

    def write(self, rows, ttl=3600):
        return apply_redis_pipeline(self.client, self.client.register_script(REDIS_APPLY), fixture.RUN,
            rows, lambda *args: None, requests=SimpleNamespace(ttl=ttl, publish=lambda *args: False))

    def keys(self, row):
        base = 'rec:feat:session:' + row.session_id
        return [base, base + ':actions', base + ':recent', base + ':events',
                'rec:feat:current_session:' + row.raw_session_id]

    def test_atomic_write_refreshes_all_five_keys_and_gc_does_not_persist(self):
        first, second = fixture.event(1), fixture.event(2)
        self.assertEqual(self.write([first]), (1, 0))
        for key in self.keys(first):
            self.assertGreater(self.client.pttl(key), 3598000)
            self.client.pexpire(key, 20000)
        retain_sessions(self.client, fixture.RUN, [first])
        self.assertTrue(all(0 < self.client.pttl(key) <= 20000 for key in self.keys(first)))
        self.assertEqual(self.write([second]), (1, 0))
        expiries = [self.client.pexpiretime(key) for key in self.keys(first)]
        self.assertEqual(len(set(expiries)), 1)
        self.assertTrue(all(self.client.pttl(key) > 3598000 for key in self.keys(first)))
        self.assertEqual(self.write([second]), (0, 1))
        self.assertEqual([self.client.pexpiretime(key) for key in self.keys(first)], expiries)

    def test_bootstrap_and_recovery_keep_positive_ttl(self):
        from bootstrap_redis import materialize_seed
        from recover_redis import restore_current_sessions
        from redis_contract import parse_time, user_key
        from user_state_storage import load_user_state
        row = fixture.event(1)
        self.write([row])
        state = load_user_state(self.client.get(user_key(fixture.RUN, row.raw_session_id)))
        users = {row.raw_session_id: state}
        materialize_seed(self.client, fixture.RUN, users, parse_time(row.event_time), 3600)
        self.assertTrue(all(self.client.ttl(key) > 3598 for key in self.keys(row)))
        restore_session_lists(self.client, fixture.RUN, users, 3600)
        restore_current_sessions(self.client, fixture.RUN, users, {row.raw_session_id: row}, 3600)
        self.assertTrue(all(self.client.ttl(key) > 3598 for key in self.keys(row)))

    def test_ttl_safety_frees_keys_when_cleanup_stops(self):
        row = fixture.event(1)
        self.write([row], ttl=1)  # Internal writer injection, not an allowed CLI value.
        time.sleep(1.1)
        self.assertEqual(self.client.exists(*self.keys(row)), 0)

    @unittest.skipUnless(os.getenv('DATA01_TEST_SIX_MINUTES') == '1', 'Enable real 361.01-second pause')
    def test_prediction_disabled_survives_real_six_minute_pause(self):
        first, second = fixture.event(1), fixture.event(2, seconds=363)
        self.write([first])
        before = [self.client.pexpiretime(key) for key in self.keys(first)]
        started = time.monotonic()
        time.sleep(361.01)
        elapsed = time.monotonic() - started
        self.assertTrue(all(self.client.exists(key) for key in self.keys(first)))
        self.assertEqual(self.write([second]), (1, 0))
        self.assertEqual(self.client.llen(self.keys(first)[3]), 2)
        self.assertTrue(all(self.client.pexpiretime(key) > expiry for key, expiry in zip(self.keys(first), before)))
        print(json.dumps({'six_minute_pause_seconds': round(elapsed, 3), 'prediction_enabled': False,
                          'same_session_events': 2, 'ttl_refreshed': True}), flush=True)


if __name__ == '__main__':
    unittest.main()
