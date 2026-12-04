import copy
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from redis_recovery_ready import latest_sessions, validate_manifest, verify_and_publish, is_ready, READY_KEY, READY_FIELDS, verify_databases
from redis_connection import connect_redis


def manifest(db=0):
    return {'db': db, 'writers_paused': True, 'run_id': 'ready-test', 'replay_run_id': 'ready-test' if db==0 else '',
            'checkpoint': '/outside/checkpoint', 'redis_server_run_id': 'unit-server',
            'delta_versions': {'gold_session_feature': 1},'live_state_policy':'retain_saved_state' if db==1 else None,
            'live_snapshot_checked':db==1,
            'behavior_boundary': {'0': 3}, 'batch_publication_manifest': '/outside/batch.json',
            'expected': {'rec:feat:session:sample': {'type': 'hash', 'subset': True,
                         'value': {'feature_revision': 'ready-test:0:2'}}}}


class BoundaryTests(unittest.TestCase):
    def test_only_latest_matching_revision_before_exclusive_boundary(self):
        row={'replay_run_id':'r','feature_version':'1','session_id':'s','behavior_partition':0,'behavior_offset':0}
        rows=[row,{**row,'behavior_offset':2},{**row,'behavior_offset':3},{**row,'replay_run_id':'other','behavior_offset':1}]
        self.assertEqual(latest_sessions(rows,run_id='r',version='1',boundary={'0':3})['s']['behavior_offset'],2)

    def test_session_partition_switch_is_rejected(self):
        row={'replay_run_id':'r','feature_version':'1','session_id':'s','behavior_partition':0,'behavior_offset':0}
        with self.assertRaises(ValueError):
            latest_sessions([row,{**row,'behavior_partition':1}],run_id='r',version='1',boundary={'0':2,'1':2})

    def test_invalid_or_unpaused_inputs_cannot_publish(self):
        for field, value in [('writers_paused',False),('delta_versions',{}),('db',True),
                             ('delta_versions',{'f':True}),('behavior_boundary',{}),('expected',{})]:
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                validate_manifest({**manifest(),field:value})


@unittest.skipUnless(os.getenv('DATA09_TEST_REDIS_URL'), 'Dedicated disposable Redis required')
class ActualRedisReadyTests(unittest.TestCase):
    def setUp(self):
        self.client=connect_redis(os.environ['DATA09_TEST_REDIS_URL'],db=0)
        self.live=connect_redis(os.environ['DATA09_TEST_REDIS_URL'],db=1)
        self.addCleanup(self.client.close);self.addCleanup(self.live.close)
        self.client.flushdb();self.live.flushdb()  # Dedicated test instance only.
        self.key=READY_KEY

    def pinned(self, db=0):
        return {**manifest(db), 'redis_server_run_id': self.client.info('server')['run_id']}

    def test_missing_key_counts_as_mismatch_and_old_marker_removed(self):
        self.client.hset(self.key,mapping={'status':'ready'})
        report=verify_and_publish(self.client,self.pinned(),self.key)
        self.assertEqual(report['match_pct'],0)
        self.assertEqual(report['differences'][0]['reason'],'missing')
        self.assertFalse(self.client.exists(self.key))

    def test_verified_current_server_only_and_no_cross_db_acceptance(self):
        self.client.hset('rec:feat:session:sample',mapping={'feature_revision':'ready-test:0:2','extra':'allowed'})
        self.assertTrue(verify_and_publish(self.client,self.pinned(),self.key)['ready'])
        self.assertTrue(is_ready(self.client,self.key,replay_run_id='ready-test'))
        self.assertFalse(is_ready(self.live,self.key,replay_run_id='ready-test'))
        self.client.hset(self.key,'redis_run_id','previous-process')
        self.assertFalse(is_ready(self.client,self.key,replay_run_id='ready-test'))

    def test_wrong_db_is_rejected(self):
        with self.assertRaises(ValueError):verify_and_publish(self.live,self.pinned(),self.key)

    def test_initial_start_checks_both_databases_independently(self):
        self.assertFalse(self.client.exists(READY_KEY))
        self.assertFalse(self.live.exists(READY_KEY))
        for client in (self.client, self.live):
            client.hset('rec:feat:session:sample', 'feature_revision', 'ready-test:0:2')
        reports=verify_databases({0:self.client,1:self.live},[self.pinned(0),self.pinned(1)])
        self.assertTrue(all(row['ready'] for row in reports.values()))
        for db,client in enumerate((self.client,self.live)):
            self.assertTrue(is_ready(client,replay_run_id='ready-test' if db==0 else None))
            self.assertEqual(set(client.hgetall(READY_KEY)),READY_FIELDS)
            self.assertEqual(client.hget(READY_KEY,'replay_run_id'),'ready-test' if db==0 else '')
        self.live.delete('rec:feat:session:sample')
        reports=verify_databases({0:self.client,1:self.live},[self.pinned(0),self.pinned(1)])
        self.assertTrue(reports['0']['ready'])
        self.assertFalse(reports['1']['ready'])
        self.assertFalse(self.live.exists(READY_KEY))

    def test_old_external_manifest_cannot_approve_new_server(self):
        self.client.hset('rec:feat:session:sample', 'feature_revision', 'ready-test:0:2')
        result=verify_and_publish(self.client,{**self.pinned(),'redis_server_run_id':'old'})
        self.assertFalse(result['ready'])
        self.assertFalse(self.client.exists(READY_KEY))

    def test_arbitrary_key_is_rejected(self):
        with self.assertRaises(ValueError):
            verify_and_publish(self.client,self.pinned(),'rec:other')

    def test_empty_initial_install_is_verified_for_both_databases(self):
        for db,client in enumerate((self.client,self.live)):
            data={**self.pinned(db),'expected':{},'behavior_boundary':{'0':0},
                  'replay_run_id':'','empty_snapshot_verified':True,'feature_history_rows':0}
            self.assertFalse(is_ready(client,replay_run_id=None))
            self.assertTrue(verify_and_publish(client,data)['ready'])
            self.assertTrue(is_ready(client,replay_run_id=None))
            client.hset('rec:feat:session:unexpected','feature_revision','stale')
            self.assertFalse(verify_and_publish(client,data)['ready'])
            self.assertFalse(client.exists(READY_KEY))

    def test_bad_timestamp_or_replay_run_is_not_ready(self):
        self.client.hset('rec:feat:session:sample','feature_revision','ready-test:0:2')
        self.assertTrue(verify_and_publish(self.client,self.pinned())['ready'])
        self.assertFalse(is_ready(self.client,replay_run_id='different-run'))
        for value in ('broken','2019-11-01T00:00:00','2019-11-01T09:00:00+09:00'):
            self.client.hset(READY_KEY,'checked_at',value)
            self.assertFalse(is_ready(self.client,replay_run_id='ready-test'))

    def test_idle_consumer_detects_a_changed_server_before_writing(self):
        from threading import Thread
        import time
        from redis_recovery_ready import run_after_redis_recovery
        self.client._data09_checked_server_run_id='old-server-process'
        calls=[]
        t=Thread(target=lambda: run_after_redis_recovery(self.client,lambda: calls.append('applied'),
                   replay_run_id='ready-test',poll_seconds=.01),daemon=True)
        t.start();time.sleep(.08)
        self.assertEqual(calls,[])
        self.client.hset('rec:feat:session:sample','feature_revision','ready-test:0:2')
        self.assertTrue(verify_and_publish(self.client,self.pinned())['ready'])
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertEqual(calls,['applied'])

    def test_writes_during_check_abort_publication(self):
        from unittest.mock import patch
        import redis_recovery_ready as module
        from redis.exceptions import WatchError
        self.client.hset('rec:feat:session:sample','feature_revision','ready-test:0:2')
        original=module.compare
        def change(pipe,expected):
            result=original(pipe,expected)
            self.client.hset('rec:feat:session:sample','feature_revision','changed')
            return result
        with patch.object(module,'compare',side_effect=change),self.assertRaises(WatchError):
            verify_and_publish(self.client,self.pinned(),self.key)
        self.assertFalse(self.client.exists(self.key))


if __name__=='__main__':unittest.main()
