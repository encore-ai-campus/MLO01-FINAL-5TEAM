"""Functional contract tests against a dedicated, disposable Redis server."""
import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06')]

from online_features import read_current_session, read_session_features, read_candidate_features
from recent_actions import session_keys
from redis_connection import connect_redis
from refined import REDIS_APPLY, apply_redis_pipeline, record_session_positions

RUN = 'data01-contract'
START = datetime(2019, 11, 1, tzinfo=timezone.utc)
TTL = 300


def event(offset, kind='view', product='100', *, browser='web-contract', user=None,
          session='web:first', seconds=None, partition=0, live=False):
    at = (START + timedelta(seconds=offset if seconds is None else seconds)).isoformat()
    return Row(source='web', source_file=None, source_row=None, event_seq=offset,
               event_id=f'web:{browser}:{offset}', sequence=offset,
               event_time=at, replay_time_utc=at, replay_run_id=None if live else RUN,
               event_type=kind, product_id=str(product), user_id=user,
               raw_session_id=browser, user_session=browser, session_id=session,
               origin_partition=partition, origin_offset=offset,
               refined_partition=partition, refined_offset=offset, status='accepted')


@unittest.skipUnless(os.getenv('DATA01_TEST_REDIS_URL'), 'Provide a dedicated disposable Redis server')
class OnlineStateContractTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'DATA06_REDIS_SENTINELS': '', 'DATA06_REDIS_SENTINEL_MASTER': ''})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.clients = {db: connect_redis(os.environ['DATA01_TEST_REDIS_URL'], db=db) for db in (0, 1)}
        for client in self.clients.values():
            self.addCleanup(client.close)
            keys = list(client.scan_iter())
            if keys:
                client.delete(*keys)
        self.client = self.clients[0]
        self.client.hset(f'rec:clock:{RUN}', 'replay_time_utc', '2019-11-01T03:00:00Z')

    def write(self, rows, *, db=0, publisher=None):
        client = self.clients[db]
        requests = Row(ttl=TTL, publish=publisher or (lambda *args: False))
        result = apply_redis_pipeline(client, client.register_script(REDIS_APPLY), RUN, rows,
                                      lambda *args: None, requests=requests)
        record_session_positions(client, RUN, rows, TTL)
        return result

    def read(self, row, *, db=0, user=None):
        async def lookup():
            from redis.asyncio import Redis
            pool = {number: Redis(connection_pool=None, **client.connection_pool.connection_kwargs)
                    for number, client in self.clients.items()}
            try:
                return await read_session_features(pool, row.session_id, user, '1',
                    (START + timedelta(hours=4)).isoformat(), replay_run_id=RUN if db == 0 else None,
                    raw_session_id=row.raw_session_id)
            finally:
                for client in pool.values():
                    await client.aclose()
        return asyncio.run(lookup())

    def test_same_session_keys_are_isolated_by_database(self):
        replay, live = event(1, product='101'), event(1, product='202', live=True)
        self.assertEqual(self.write([replay]), (1, 0))
        self.assertEqual(self.write([live], db=1), (1, 0))
        self.assertEqual(self.read(replay)['current_events'][0]['product_id'], '101')
        self.assertEqual(self.read(live, db=1)['current_events'][0]['product_id'], '202')
        self.assertIsNotNone(self.read(live, db=1)['session']['available_at'])
        for client in self.clients.values():
            self.assertFalse(list(client.scan_iter(match='feat:*')))

    def test_anonymous_purchase_survives_login_and_browser_isolation(self):
        rows = [event(1), event(2, 'purchase', '101'), event(3, user='42'),
                event(4, 'purchase', '102', user='42')]
        self.assertEqual(self.write(rows), (4, 0))
        anonymous = self.read(rows[-1])
        logged_in = self.read(rows[-1], user='42')
        self.assertEqual(set(anonymous['browser_purchases']), {'101', '102'})
        self.assertIsNone(anonymous['purchase_history'])
        self.assertEqual(set(logged_in['purchase_history']['items']), {'102'})
        self.assertEqual(set(logged_in['browser_purchases']), {'101', '102'})
        other = event(1, browser='web-other', session='web:other')
        self.write([other])
        self.assertEqual(self.read(other)['browser_purchases'], [])
        self.assertFalse(self.client.exists('rec:feat:user:None:purchased'))

    def test_full_history_retains_repeats_purchases_and_filtered_positions(self):
        rows = [event(i, product='100' if i < 4 else str(100 + i)) for i in range(1, 31)]
        rows += [event(31, 'purchase', '100'), event(32, product='132')]
        published = []
        self.assertEqual(self.write(rows, publisher=lambda *args: published.append(args)), (32, 0))
        self.assertEqual(len(published), 30)
        self.assertEqual(self.write(rows), (0, 32))
        filtered = event(33, seconds=0, session=None)
        filtered.status = 'late'
        record_session_positions(self.client, RUN, [filtered], TTL)
        filtered2 = event(34, session=None)
        filtered2.status = 'duplicate'
        record_session_positions(self.client, RUN, [filtered2], TTL)
        result = self.read(rows[-1])
        history = result['current_events']
        self.assertEqual(len(history), 32)
        self.assertEqual([e['event_id'] for e in history], [row.event_id for row in rows])
        self.assertEqual([e['product_id'] for e in history[:3]], ['100'] * 3)
        self.assertEqual(history[30]['event_type'], 'purchase')
        self.assertEqual(history[0]['source'], 'web')
        self.assertIsNone(history[0]['source_file'])
        self.assertIsNone(history[0]['source_row'])
        key, actions = session_keys(rows[0].session_id)
        self.assertEqual(self.client.llen(actions), 5)
        self.assertEqual(self.client.llen(key + ':recent'), 20)
        self.assertEqual(self.client.hget('rec:feat:current_session:web-contract', 'processed_position'), RUN + ':0:34')
        self.assertEqual(self.client.hget(key, 'feature_revision'), RUN + ':0:32')
        self.assertEqual(self.client.pexpiretime(key), self.client.pexpiretime(key + ':events'))
        self.assertEqual(self.client.pexpiretime(key), self.client.pexpiretime(actions))
        destination = os.getenv('DATA01_TEST_OUTPUT')
        if destination:
            Path(destination).mkdir(parents=True, exist_ok=True)
            (Path(destination) / 'full-session-example.json').write_text(
                json.dumps(result, indent=2), encoding='utf-8')

    def test_exact_boundary_keeps_history_and_next_session_deletes_old_list(self):
        first = event(1, seconds=0)
        exact = event(2, seconds=1800)
        self.write([first, exact])
        self.assertEqual(len(self.read(exact)['current_events']), 2)
        next_visit = event(3, seconds=3600.001, session='web:next')
        self.write([next_visit])
        self.assertEqual(len(self.read(next_visit)['current_events']), 1)
        old, actions = session_keys(first.session_id)
        self.assertFalse(self.client.exists(old, actions, old + ':events', old + ':recent'))

    def test_failed_ack_cannot_advance_any_redis_state(self):
        first, second = event(1), event(2, 'cart')
        self.write([first])
        before = {key: self.client.dump(key) for key in self.client.scan_iter()}
        def fail(*args):
            raise RuntimeError('Kafka did not acknowledge')
        with self.assertRaisesRegex(RuntimeError, 'did not acknowledge'):
            self.write([second], publisher=fail)
        self.assertEqual({key: self.client.dump(key) for key in self.client.scan_iter()}, before)
        self.assertEqual(self.write([second]), (1, 0))
        self.assertEqual(self.write([second]), (0, 1))

    def test_purchase_merge_max_time_partition_positions_and_30_day_boundary(self):
        rows = [event(1, 'purchase', browser='web-A', user='42', seconds=100, partition=0),
                event(1, 'purchase', browser='web-B', user='42', seconds=90, partition=1)]
        for row in rows:
            self.write([row])
        state = self.read(rows[0], user='42')['purchase_history']
        self.assertEqual(datetime.fromisoformat(state['items']['100']), START + timedelta(seconds=100))
        self.assertEqual(set(state['last_positions']), {0, 1})
        cutoff = START - timedelta(days=30) + timedelta(hours=4)
        key = 'rec:feat:browser:web-A:purchased'
        items = {'old': cutoff.isoformat(), 'new': (cutoff + timedelta(microseconds=1)).isoformat()}
        self.client.hset(key, mapping={'items': json.dumps(items), 'last_positions': '{}'})
        self.assertEqual(self.read(rows[0])['browser_purchases'], ['new'])

    def test_reader_rejects_wrong_db_for_all_three_functions(self):
        async def verify():
            from redis.asyncio import Redis
            async with Redis(**self.client.connection_pool.connection_kwargs) as client:
                for call in (
                    lambda: read_current_session(client, 'web-contract', replay_run_id=None),
                    lambda: read_session_features(client, 'web:first', None, '1', START.isoformat(), replay_run_id=None),
                    lambda: read_candidate_features(client, ['100'], '1', replay_run_id=None),
                ):
                    with self.assertRaisesRegex(ValueError, 'database 1'):
                        await call()
        asyncio.run(verify())

    def test_shared_restore_writer_restores_full_history_and_browser_purchases(self):
        from recover_redis import restore_serving_keys
        rows = [event(1), event(2, 'purchase', '101'), event(3, user='42')]
        self.write(rows)
        expected = self.read(rows[-1], user='42')
        self.assertEqual(restore_serving_keys(self.client, RUN, {}, rows, TTL), 3)
        record_session_positions(self.client, RUN, rows, TTL)
        self.assertEqual(self.read(rows[-1], user='42'), expected)

    def test_public_state_written_without_prediction_producer(self):
        row = event(1)
        self.assertEqual(apply_redis_pipeline(self.client, self.client.register_script(REDIS_APPLY),
                         RUN, [row], lambda *args: None), (1, 0))
        self.assertEqual(self.read(row)['current_events'][0]['event_id'], row.event_id)

    def test_fresh_replay_resets_only_db0_features(self):
        from reco.replay_status import RedisReplayStatus
        from reco.replay_parquet import ReplayClock
        self.client.hset('rec:clock:current', 'last_run_id', 'previous-run')
        self.client.set('rec:feat:browser:web-old:purchased', 'old')
        self.clients[1].set('rec:feat:browser:web-old:purchased', 'live')
        self.client.set('catalog:keep', 'catalog')
        with self.assertRaisesRegex(ValueError, 'database 0'):
            RedisReplayStatus(self.clients[1], RUN, lambda: {})
        status = RedisReplayStatus(self.client, RUN, lambda: {})
        status.start(ReplayClock(START.timestamp(), 10))
        status.close()
        self.assertIsNone(self.client.get('rec:feat:browser:web-old:purchased'))
        self.assertEqual(self.clients[1].get('rec:feat:browser:web-old:purchased'), 'live')
        self.assertEqual(self.client.get('catalog:keep'), 'catalog')


if __name__ == '__main__':
    result = unittest.main(verbosity=2, exit=False).result
    destination = os.getenv('DATA01_TEST_OUTPUT')
    if destination:
        report = {'tests_run': result.testsRun, 'failures': len(result.failures),
                  'errors': len(result.errors), 'skipped': len(result.skipped),
                  'passed': result.wasSuccessful() and not result.skipped,
                  'tests': sorted(name for name in dir(OnlineStateContractTests) if name.startswith('test_'))}
        Path(destination).mkdir(parents=True, exist_ok=True)
        (Path(destination) / 'verification.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    sys.exit(0 if result.wasSuccessful() and not result.skipped else 1)
