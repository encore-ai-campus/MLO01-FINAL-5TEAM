import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from reco.kafka_replay import DurableReplaySink
from reco.replay_parquet import ReplayClock
from confluent_kafka import KafkaError, KafkaException


class Message:
    def __init__(self, offset): self.value = offset
    def partition(self): return 0
    def offset(self): return self.value


class Producer:
    def __init__(self, fail_delivery=False, ambiguous_commit=False):
        self.visible, self.staged = [], []
        self.fail_delivery, self.ambiguous_commit = fail_delivery, ambiguous_commit
        self.aborts, self.commits, self.started = 0, 0, 0
        self.callbacks = []
        self.committed = False
    def init_transactions(self, timeout): pass
    def begin_transaction(self):
        self.started += 1; self.staged = []; self.callbacks = []; self.committed = False
    def produce(self, topic, **options):
        self.staged.append((topic, options['value']))
        if options.get('on_delivery'): self.callbacks.append(options['on_delivery'])
    def flush(self, timeout):
        error = KafkaError(KafkaError._MSG_TIMED_OUT) if self.fail_delivery else None
        self.fail_delivery = False
        for i, callback in enumerate(self.callbacks): callback(error, Message(i))
        self.callbacks = []
        return 0
    def commit_transaction(self, timeout):
        self.commits += 1
        if not self.committed:
            self.visible.extend(self.staged); self.committed = True
        if self.ambiguous_commit:
            self.ambiguous_commit = False
            raise KafkaException(KafkaError(KafkaError._TIMED_OUT, retriable=True))
    def abort_transaction(self, timeout): self.aborts += 1; self.staged = []


class DurableReplayTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        self.source = Path(self.folder.name)/'input'; self.source.write_bytes(b'fixed input')
        self.args = SimpleNamespace(source=self.source, replay_run_id=None, kafka_progress_key='unit-run',
            kafka_topic='actions', kafka_progress_topic='progress', kafka_bootstrap='not-connected',
            kafka_user_key=True, speed=10, start=None, end=None, max_events=None,
            decision_id_retention_seconds=10800, kafka_delivery_timeout_ms=6000,
            kafka_request_timeout_ms=2000, kafka_retry_backoff_seconds=.001, kafka_in_flight=2)
    def sink(self, producer, restored=None):
        # Constructor still validates restored contracts; the fake only replaces I/O.
        with patch.object(DurableReplaySink, '_read_progress', return_value=restored):
            return DurableReplaySink(self.args, producer=producer, sleep=lambda _:None)
    def events(self):
        return [dict(event_time='2019-11-01T00:00:00+00:00', source='2019-Nov.csv.gz',
                     event_seq=i, event_id=f'2019-Nov.csv.gz:{i}', user_id='1') for i in range(2)]
    def test_delivery_timeout_aborts_whole_batch_then_delivers_once(self):
        producer=Producer(fail_delivery=True); sink=self.sink(producer)
        for event in self.events():sink(event)
        self.assertEqual(producer.aborts,1)
        self.assertEqual([json.loads(v)['event_id'] for t,v in producer.visible if t=='actions'],
                         ['2019-Nov.csv.gz:0','2019-Nov.csv.gz:1'])
        self.assertEqual(sink.progress['count'],2)
    def test_ambiguous_commit_retries_commit_not_events(self):
        producer=Producer(ambiguous_commit=True);sink=self.sink(producer)
        for event in self.events():sink(event)
        self.assertEqual(producer.started,1);self.assertEqual(producer.commits,2)
        self.assertEqual(len([v for t,v in producer.visible if t=='actions']),2)
    def test_acknowledged_source_cursor_and_progress_are_in_same_transaction(self):
        producer=Producer();sink=self.sink(producer)
        for event in self.events():sink(event)
        progress=json.loads([v for t,v in producer.visible if t=='progress'][0])
        self.assertEqual(progress['count'],2);self.assertEqual(progress['cursor'][2],1)
        self.assertEqual(progress['positions'],{'0':2})
    def test_source_change_is_rejected_before_replay(self):
        sink=self.sink(Producer());saved=copy.deepcopy(sink.progress)
        self.source.write_bytes(b'different input')
        with self.assertRaisesRegex(ValueError,'changed'):self.sink(Producer(),saved)
    def test_completed_restart_does_not_emit_again(self):
        producer=Producer();sink=self.sink(producer)
        for event in self.events():sink(event)
        sink.flush(completed=True);saved=copy.deepcopy(sink.progress)
        restarted=self.sink(Producer(),saved)
        self.assertTrue(restarted.progress['completed']);self.assertEqual(restarted.progress['count'],2)
    def test_transport_wait_freezes_clock_without_blocking_lock(self):
        now=[0.];clock=ReplayClock(0,10,now=lambda:now[0]);now[0]=1
        with clock.transport_hold():
            now[0]=46
            self.assertEqual(clock.status()['replay_time'],'1970-01-01T00:00:10+00:00')
            self.assertTrue(clock.changed.acquire(blocking=False));clock.changed.release()
        now[0]=47
        self.assertEqual(clock.status()['replay_time'],'1970-01-01T00:00:20+00:00')

    def test_malformed_cursor_is_rejected(self):
        sink=self.sink(Producer());saved=copy.deepcopy(sink.progress);saved['cursor']=['bad','file',True]
        with self.assertRaisesRegex(ValueError,'cursor'):self.sink(Producer(),saved)


class CursorReplayTests(unittest.TestCase):
    def test_writer_lease_wait_does_not_advance_resumed_clock(self):
        from datetime import datetime, timezone
        import pyarrow as pa
        import pyarrow.parquet as pq
        from reco.replay_parquet import replay, ReplayClock
        wall=[0.]
        class Sink:
            blocking=True
            def __call__(self,event):self.position=self.clock.status()['replay_time']
            def flush(self):pass
        class Status:
            remote_resume=False
            no_day_pause=True
            def assert_run_available(self):pass
            def start(self,clock):self.clock=clock;wall[0]+=35
            def close(self):self.clock.stop()
            def record_final(self,*args):pass
        with TemporaryDirectory() as folder:
            source=Path(folder)/'events.parquet';at=datetime(2019,11,1,tzinfo=timezone.utc)
            pq.write_table(pa.Table.from_pylist([dict(event_time=at,source_file='2019-Nov.csv.gz',
                source_row=i,event_id=f'2019-Nov.csv.gz:{i}') for i in range(2)]),source)
            factory=lambda start,speed,**kwargs:ReplayClock(start,speed,now=lambda:wall[0],**kwargs)
            sink=Sink()
            with patch('reco.replay_parquet.ReplayClock',factory):
                self.assertEqual(replay(source,None,10,sink=sink,redis_status=Status(),
                    resume_cursor=[at.isoformat(),'2019-Nov.csv.gz',0],initial_count=1),2)
            self.assertEqual(sink.position,at.isoformat())

    def test_restart_before_unrecorded_midnight_keeps_daily_cutoff(self):
        from datetime import datetime
        import pyarrow as pa
        import pyarrow.parquet as pq
        import fakeredis
        from reco.replay_parquet import replay
        from reco.replay_status import RedisReplayStatus
        class Sink:
            blocking=True
            def __init__(self):self.rows=[]
            def __call__(self,event):self.rows.append(event)
            def flush(self):pass
        with TemporaryDirectory() as folder:
            source=Path(folder)/'events.parquet'
            times=['2019-11-01T23:59:59+00:00','2019-11-02T00:00:01+00:00','2019-11-02T00:00:02+00:00']
            pq.write_table(pa.Table.from_pylist([dict(event_time=datetime.fromisoformat(at),
                source_file='2019-Nov.csv.gz',source_row=i,event_id=f'2019-Nov.csv.gz:{i}')
                for i,at in enumerate(times)]),source)
            client=fakeredis.FakeRedis(decode_responses=True);sink=Sink()
            status=RedisReplayStatus(client,'resume-day',lambda:{'0':1+len(sink.rows)},
                interval=.01,no_day_pause=True,behavior_topic='actions',
                durable_progress={'contract':{'execution_key':'resume-day','action_topic':'actions'}})
            self.assertEqual(replay(source,None,1000000,sink=sink,redis_status=status,
                resume_cursor=[times[0],'2019-Nov.csv.gz',0],initial_count=1),3)
            day=json.loads(client.hget('rec:replay:boundaries:resume-day','2019-11-02T00:00:00Z'))
            self.assertEqual(day['behavior_end_offsets'],{'0':1})
            self.assertEqual(day['last_emitted_event_time_utc'],times[0])
            client.close()

    def test_equal_timestamp_rows_resume_after_exact_source_row(self):
        from datetime import datetime, timezone
        import pyarrow as pa
        import pyarrow.parquet as pq
        from reco.replay_parquet import replay
        with TemporaryDirectory() as folder:
            source=Path(folder)/'events.parquet';at=datetime(2019,11,1,tzinfo=timezone.utc)
            pq.write_table(pa.Table.from_pylist([dict(event_time=at,source_file='2019-Nov.csv.gz',source_row=i,
                event_id=f'2019-Nov.csv.gz:{i}') for i in range(3)]),source)
            rows=[]
            self.assertEqual(replay(source,None,10,sink=rows.append,
                resume_cursor=[at.isoformat(),'2019-Nov.csv.gz',1],initial_count=2,max_events=3),3)
            self.assertEqual([r['event_id'] for r in rows],['2019-Nov.csv.gz:2'])

    def test_stopped_replay_is_not_labeled_source_complete(self):
        from datetime import datetime, timezone
        import pyarrow as pa
        import pyarrow.parquet as pq
        from reco.replay_parquet import replay
        class Sink:
            blocking=True
            def __call__(self,event):self.clock.stop()
            def flush(self):pass
        with TemporaryDirectory() as folder:
            source=Path(folder)/'events.parquet';at=datetime(2019,11,1,tzinfo=timezone.utc)
            pq.write_table(pa.Table.from_pylist([dict(event_time=at,source_file='2019-Nov.csv.gz',source_row=i,
                event_id=f'2019-Nov.csv.gz:{i}') for i in range(2)]),source)
            sink=Sink();self.assertEqual(replay(source,None,10,sink=sink),1)
            self.assertEqual(sink.replay_end_reason,'stopped')


if __name__ == '__main__':unittest.main()
