"""Production daily publisher must wait itself, including a fresh task process."""
import json,os,sys,time,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from threading import Thread
from types import SimpleNamespace as Row
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data06'))


@unittest.skipUnless(os.getenv('DATA09_TEST_REDIS_URL'),'Dedicated disposable Redis required')
class DailyRecoveryTests(unittest.TestCase):
    def setUp(self):
        from redis_connection import connect_redis
        self.client=connect_redis(os.environ['DATA09_TEST_REDIS_URL'],db=0)
        self.addCleanup(self.client.close);self.client.flushdb()
        self.run='daily-review';self.at=datetime(2019,11,18,tzinfo=timezone.utc)
        self.client.hset('rec:clock:'+self.run,'replay_time_utc',(self.at+timedelta(days=5)).isoformat())

    def ready(self):
        from redis_recovery_ready import verify_and_publish
        manifest={'db':0,'run_id':self.run,'replay_run_id':self.run,'writers_paused':True,
          'redis_server_run_id':self.client.info('server')['run_id'],'checkpoint':'/outside/checkpoint.json',
          'delta_versions':{'gold_session_feature':0},'behavior_boundary':{'0':0},'expected':{},
          'empty_snapshot_verified':True,'feature_history_rows':0}
        return verify_and_publish(self.client,manifest)

    def rows(self):
        return [Row(user_id='7',items=[Row(product_id='100',parts=[Row(owner='',views=1,carts=0,
                    last=Row(at=self.at-timedelta(minutes=1),partition=0,offset=0,event_type='view'))])])]

    def waiting_publication(self,stale):
        from online_features.daily_interest import publish
        if stale:
            self.client.hset('rec:redis:recovered',mapping={'redis_run_id':'previous-server',
                'checked_at':datetime.now(timezone.utc).isoformat(),'replay_run_id':self.run})
        consumed=[];result=[];errors=[]
        def iterator():
            for row in self.rows():consumed.append(1);yield row
        def call():
            try:result.append(publish(self.client,iterator(),cutoff=self.at,definition_version='1',run_id=self.run))
            except BaseException as e:errors.append(repr(e))
        thread=Thread(target=call,daemon=True);thread.start();time.sleep(.12)
        self.assertEqual(consumed,[])
        self.assertEqual(list(self.client.scan_iter(match='rec:feat:*')),[])
        self.assertEqual(result,[])
        self.assertTrue(self.ready()['ready'])
        thread.join(3)
        self.assertFalse(thread.is_alive());self.assertEqual(errors,[])
        self.assertEqual(result,[True]);self.assertEqual(consumed,[1])
        self.assertTrue(self.client.hget('rec:feat:interest:v1','_generation'))

    def test_missing_marker_blocks_production_daily_publish_before_consuming_rows(self):
        self.waiting_publication(False)

    def test_stale_marker_blocks_a_fresh_daily_task(self):
        self.waiting_publication(True)

    def test_recovery_path_requires_stopped_writers_and_invalidated_marker(self):
        from online_features.daily_interest import publish_for_recovery
        kwargs=dict(cutoff=self.at,definition_version='1',run_id=self.run)
        with self.assertRaises(ValueError):publish_for_recovery(self.client,self.rows(),**kwargs)
        self.assertTrue(self.ready()['ready'])
        with self.assertRaises(ValueError):
            publish_for_recovery(self.client,self.rows(),writers_stopped=True,**kwargs)
        self.client.delete('rec:redis:recovered')
        self.assertTrue(publish_for_recovery(self.client,self.rows(),writers_stopped=True,**kwargs))
        self.assertFalse(self.client.exists('rec:redis:recovered'))

    def test_mid_publication_error_does_not_retry_an_exhausted_iterator(self):
        from online_features.daily_interest import publish,PUBLISH
        from redis.exceptions import ConnectionError
        self.assertTrue(self.ready()['ready'])
        consumed=[]
        def one_pass():
            for row in self.rows():consumed.append(1);yield row
        original=self.client.eval
        def fail(script,*args):
            if script==PUBLISH:raise ConnectionError('injected mid-publication connection error')
            return original(script,*args)
        with patch.object(self.client,'eval',side_effect=fail),self.assertRaises(ConnectionError):
            publish(self.client,one_pass(),cutoff=self.at,definition_version='1',run_id=self.run)
        self.assertEqual(consumed,[1])
        self.assertFalse(self.client.exists('rec:feat:interest:v1'))
        # The external task retry constructs a fresh iterator from the pinned input.
        self.assertTrue(publish(self.client,iter(self.rows()),cutoff=self.at,definition_version='1',run_id=self.run))
