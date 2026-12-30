"""Exercise the real Kafka sink loop's pending-batch/commit ordering on Redis."""
import json,os,sys,time,unittest
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace as Row
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data06'))


@contextmanager
def isolated_worker_metrics():
    """Each worker normally owns its process. Isolate metrics in a shared test process."""
    from prometheus_client import CollectorRegistry, Histogram

    histogram = partial(Histogram, registry=CollectorRegistry())
    with patch('prometheus_client.start_http_server'), patch('prometheus_client.Histogram', histogram):
        yield


def readiness_observer(waiting):
    from redis_recovery_ready import is_ready

    def observe_ready(*args, **kwargs):
        ready = is_ready(*args, **kwargs)
        if not ready:
            waiting.set()
        return ready

    return observe_ready


@unittest.skipUnless(os.getenv('DATA09_TEST_REDIS_URL') and sys.platform!='win32',
                     'Dedicated Redis and the Linux Kafka sink runtime required')
class WorkerRecoveryTests(unittest.TestCase):
    def wait_for_pending_batch(self, thread, reached, errors):
        deadline = time.monotonic() + 30
        while thread.is_alive() and time.monotonic() < deadline and not reached():
            time.sleep(.01)
        self.assertEqual(errors, [])
        self.assertTrue(reached(), "Worker did not reach the pending batch within 30 seconds")
        time.sleep(.08)  # Allow a premature write or commit to surface.
        self.assertEqual(errors, [])
        self.assertTrue(thread.is_alive())

    def exercise(self,failure_point,initially_ready=True):
        import redis_kafka as sink
        from redis.exceptions import ConnectionError
        from redis_connection import connect_redis
        from redis_recovery_ready import verify_and_publish
        from user_state_storage import load_user_state
        client=connect_redis(os.environ['DATA09_TEST_REDIS_URL'],db=0)
        self.addCleanup(client.close);client.flushdb()
        run='worker-recovery';event_id='web:pending:1';sid=event_id
        payload={'run_id':run,'source':'web','source_file':None,'source_row':None,'event_seq':1,'sequence':1,
          'event_id':event_id,'event_time':'2019-11-01T00:00:00Z','replay_time_utc':'2019-11-01T00:00:00Z',
          'replay_run_id':run,'event_type':'view','product_id':'100','user_id':None,'raw_session_id':'browser',
          'session_id':sid,'origin_partition':0,'origin_offset':0,'status':'accepted','origin_broker_ms':1,'decision_ms':2}
        record=Row(error=lambda:None,partition=lambda:0,offset=lambda:0,
                   value=lambda:json.dumps(payload).encode(),timestamp=lambda:(1,3))
        class Finished(Exception):pass
        class Source:
            calls=0
            def consume(self,**kwargs):
                self.calls+=1
                if self.calls==1:return [record]
                raise Finished()
        source=Source();commits=[];errors=[];calls=[]
        original=getattr(sink,failure_point or 'apply_redis_pipeline')
        def flaky(*args,**kwargs):
            calls.append(1)
            if failure_point and len(calls)==1:
                client.delete('rec:redis:recovered')
                raise ConnectionError('deliberate Redis transport failure')
            return original(*args,**kwargs)
        args=Row(run_id=run,fail=None,batch_size=100,benchmark_progress=False,prediction_topic=None,
                 session_safety_ttl_seconds=3600,live_action_clock=False)
        def target():
            try:sink.poll_records(args,None,source,client,lambda p:commits.append(p))
            except Finished:pass
            except BaseException as e:errors.append(repr(e))
        initial_manifest={'db':0,'run_id':run,'replay_run_id':run,'writers_paused':True,
              'redis_server_run_id':client.info('server')['run_id'],'checkpoint':'/outside/kafka-boundary.json',
              'delta_versions':{'gold_session_feature':0},'behavior_boundary':{'0':0},
              'batch_publication_manifest':'/outside/batch.json','expected':{},
              'empty_snapshot_verified':True,'feature_history_rows':0}
        if initially_ready:self.assertTrue(verify_and_publish(client,initial_manifest)['ready'])
        waiting = Event()

        # Wait until the actual Redis readiness gate has blocked the consumed batch.
        with isolated_worker_metrics(), patch('redis_recovery_ready.is_ready', new=readiness_observer(waiting)), \
                patch.object(sink, failure_point or 'apply_redis_pipeline', side_effect=flaky):
            thread=Thread(target=target,daemon=True);thread.start()
            self.wait_for_pending_batch(thread, waiting.is_set, errors)
            self.assertEqual(commits,[])
            self.assertEqual(source.calls,1)  # Already consumed batch is not discarded/repolled.
            if not initially_ready:
                self.assertEqual(calls,[])
                self.assertFalse(client.exists(f'data06:{run}:user:browser'))
            expected=({'rec:feat:session:'+sid:{'type':'hash','subset':True,
                       'value':{'feature_revision':run+':0:0'}}} if failure_point=='record_session_positions' else {})
            manifest={'db':0,'run_id':run,'replay_run_id':run,'writers_paused':True,
              'redis_server_run_id':client.info('server')['run_id'],'checkpoint':'/outside/kafka-boundary.json',
              'delta_versions':{'gold_session_feature':0},'behavior_boundary':{'0':1 if expected else 0},
              'batch_publication_manifest':'/outside/batch.json','expected':expected,
              'empty_snapshot_verified':not expected,'feature_history_rows':1 if expected else 0}
            self.assertTrue(verify_and_publish(client,manifest)['ready'])
            thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors,[])
        self.assertEqual(commits,[{'0':1}])
        self.assertEqual(source.calls,2)
        state=load_user_state(client.get(f'data06:{run}:user:browser'))
        self.assertEqual([e['event_id'] for e in state['history']],[event_id])
        self.assertEqual(client.llen('rec:feat:session:'+sid+':events'),1)

    def test_write_failure_keeps_batch_and_commit_waits_for_recovery(self):
        self.exercise('apply_redis_pipeline')

    def test_position_failure_does_not_commit_or_duplicate_history(self):
        self.exercise('record_session_positions')

    def test_fresh_sink_cannot_apply_first_batch_before_ready(self):
        self.exercise(None,initially_ready=False)
