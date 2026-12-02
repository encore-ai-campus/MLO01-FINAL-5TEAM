"""Small real Kafka/Spark/Delta/Redis bootstrap, recovery and resume acceptance run."""
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace as Args
from uuid import uuid4

from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import NewTopic
from redis import Redis
from pyspark.sql import functions as F

from bootstrap_redis import bootstrap
from online_features import read_current_session, read_session_features
from recover_redis import restore
from refined import action_table, delta_worker, spark_decision_worker
from stream import spark_session
from tool_kafka import acknowledged_producer, create_topics, read_snapshot, send_record

START = datetime(2019, 11, 1, tzinfo=timezone.utc)
OUTPUT = Path('/results')


def snapshot(client, run):
    values = {}
    for key in sorted(client.scan_iter()):
        if not key.startswith(('rec:feat:', f'data06:{run}:')):
            continue
        kind = client.type(key)
        value = client.hgetall(key) if kind == 'hash' else client.lrange(key, 0, -1) if kind == 'list' else client.get(key)
        def decode(value):
            if isinstance(value, dict):
                return {k: decode(v) for k, v in value.items()}
            if isinstance(value, list):
                return [decode(v) for v in value]
            try:
                return json.loads(value)
            except (ValueError, TypeError):
                return value
        values[key] = decode(value)
    return values


def main():
    run = 'data06-' + uuid4().hex[:8]
    root = OUTPUT / 'checkpoint' / run
    root.mkdir(parents=True)
    kafka, redis_url = os.environ['VERIFY_KAFKA'], os.environ['VERIFY_REDIS']
    topics = {kind: f'{run}-{kind}' for kind in ('behavior', 'clean', 'prediction')}
    create_topics(kafka, [NewTopic(t, 2, 1, config={'message.timestamp.type': 'LogAppendTime'}) for t in topics.values()])
    os.environ['DATA06_ACTION_DELTA_URI'] = (OUTPUT / 'object-tables').as_uri()
    spark = spark_session('data06-bootstrap-recovery')
    spark.sparkContext.setLogLevel('ERROR')
    spark.conf.set('spark.sql.shuffle.partitions', '2')
    spark.conf.set('spark.databricks.delta.snapshotPartitions', '2')
    client = Redis.from_url(redis_url, decode_responses=True)
    child = None
    report = {'run_id': run, 'phases': [], 'scope': 'small real integration; performance not measured'}
    def phase(name):
        report['phases'].append(name)
        print('DATA06_PHASE ' + name, flush=True)
    try:
        seed_rows = [
            (-30*86400, 42, 900, 'purchase'), (-29*86400, 42, 901, 'purchase'),
            (-6*86400, 42, 902, 'cart'), (-1200, 42, 100, 'view'), (-900, 42, 100, 'view'),
            (-1800, 43, 110, 'view'), (-1801, 44, 120, 'view'), (-60, 46, 130, 'view'),
            (0, 42, 9999, 'purchase'), (1, 999, 9999, 'view'),
        ]
        frame = spark.createDataFrame([(f'2019-Oct.csv.gz:{i}', '2019-Oct.csv.gz', i,
             START + timedelta(seconds=seconds), user, product, kind)
             for i, (seconds, user, product, kind) in enumerate(seed_rows)],
            'event_id string, source_file string, source_row long, event_time timestamp, '
            'user_id long, product_id long, event_type string')
        source = OUTPUT / 'seed.parquet'
        frame.write.parquet(str(source))
        batch = OUTPUT / 'batch-history'
        # Keep the write separate so the exact-availability probe remains a real Delta revision.
        batch_frame = spark.createDataFrame([
            ('user', '42', 4, 1, START-timedelta(days=1), START-timedelta(seconds=1)),
            ('user', '42', 999, 999, START-timedelta(days=1), START),
            ('item', '100', 2, 7, START-timedelta(days=1), START-timedelta(seconds=1)),
        ], 'kind string, entity string, metric_a long, metric_b long, as_of timestamp, available_at timestamp')
        batch_frame.write.format('delta').save(str(batch))
        phase('bootstrap-before-start')
        bootstrap(spark, Args(bootstrap_input=[str(source)], start=START, run_id=run, redis_url=redis_url,
                  batch_history=batch, session_safety_ttl_seconds=600, feature_definition_version='1'), root)
        assert spark.read.format('delta').load(str(root / 'bootstrap_history')).count() == 8
        assert client.hget('rec:feat:current_session:42', 'session_id') == '2019-Oct.csv.gz:3'
        assert client.hget('rec:feat:current_session:43', 'session_id') == '2019-Oct.csv.gz:5'
        assert not client.exists('rec:feat:current_session:44', 'data06:' + run + ':user:999')
        assert set(json.loads(client.hget('rec:feat:user:42:purchased', 'items'))) == {'901'}
        assert json.loads(client.hget('rec:feat:user:v1:42', 'features')) == {'views_30d': 4, 'purchases_30d': 1}
        assert client.llen('rec:feat:session:2019-Oct.csv.gz:3:events') == 2
        assert (root/'batch-publication.json').exists()
        args = Args(run_id=run, topic=topics['behavior'], refined_topic=topics['clean'], kafka=kafka,
            allowed_lateness_seconds=60, judge_run_id=run+'-judge', live_action_clock=False,
            decision_id_retention_seconds=10800, decision_publisher='driver', decision_trim_shuffle_payload=False,
            decision_state_partitions=2, decision_changelog=False, decision_collection='collect',
            decision_cache_last_order=False, benchmark_progress=False, fail='', fail_decision_after_batch=0,
            continuous=False, trigger=None, batch_size=1000, feature_version='1',
            feature_price_bands={}, feature_dwell_cap_ms=1800000)
        def wire(seq, user, seconds, kind='view', product=100):
            return dict(event_id=f'2019-Nov.csv.gz:{seq}', source='2019-Nov.csv.gz', event_seq=seq,
                event_time=(START+timedelta(seconds=seconds)).isoformat(), user_id=user,
                event_type=kind, product_id=product)
        browser, browser2, filtered = 'web-'+str(uuid4()), 'web-'+str(uuid4()), 'web-'+str(uuid4())
        def web(seq, raw, seconds, kind='view', user=None, product=200):
            at = (START+timedelta(seconds=seconds)).isoformat()
            return dict(schema_version='2', source='web', replay_run_id=run, raw_session_id=raw,
                event_id='web:'+str(uuid4()), sequence=seq, occurred_at=at, replay_clock_at=at,
                produced_at=datetime.now(timezone.utc).isoformat(), user_id=user,
                event_type=kind, product_id=str(product), category_id='9', price=10.0,
                source_file=None, source_row=None)
        r0, r1, r2 = wire(0, 42, 0, 'cart'), wire(1, 43, 0), wire(2, 44, 2)
        w0, w1, w2 = web(1, browser, 1, 'purchase', product=201), web(2, browser, 2, user='web-42'), web(1, browser2, 3, user='web-42')
        def send(rows):
            with acknowledged_producer(kafka) as producer:
                for partition, event in rows:
                    key = event.get('raw_session_id') or str(event['user_id'])
                    send_record(producer, topics['behavior'], key=key.encode(), value=json.dumps(event).encode(), partition=partition, timeout=30)
        send([(0,r0),(0,r1),(0,r2),(1,w0),(1,w1),(1,w2)])
        phase('spark-initial-state-and-first-decision')
        spark_decision_worker(spark, args, root)
        first_clean = [json.loads(row.value()) for row in read_snapshot(kafka, topics['clean'], timeout=30)]
        assert next(row for row in first_clean if row['event_id']==r0['event_id'])['session_id']=='2019-Oct.csv.gz:3'
        assert next(row for row in first_clean if row['event_id']==r1['event_id'])['session_id']=='2019-Oct.csv.gz:5'
        assert next(row for row in first_clean if row['event_id']==r2['event_id'])['session_id']==r2['event_id']
        send([(0,r0),(0,wire(3,42,-1260)),(1,web(1,filtered,-86400))])
        spark_decision_worker(spark, args, root)
        phase('normal-redis-direct')
        def ends(topic):
            c=Consumer({'bootstrap.servers':kafka,'group.id':run+'-inspect','enable.auto.commit':False})
            try:
                return {str(p):c.get_watermark_offsets(TopicPartition(topic,p),timeout=10)[1] for p in (0,1)}
            finally: c.close()
        clean_end, behavior_end = ends(topics['clean']), ends(topics['behavior'])
        base = [sys.executable, '-u', str(Path(__file__).with_name('stream.py')), '--stage','redis',
            '--run-id',run,'--topic',topics['behavior'],'--refined-topic',topics['clean'],'--kafka',kafka,
            '--redis-url',redis_url,'--continuous','--redis-direct','--redis-direct-offsets','kafka',
            '--prediction-topic',topics['prediction'],'--prediction-input-calculator','libs.features.redis_purchase_inputs:calculate',
            '--prediction-input-version','data06-test','--replay-prediction-permille','1000','--session-safety-ttl-seconds','600']
        def start_writer(label, receipt=None):
            nonlocal child
            log=(OUTPUT/f'{label}.log').open('w')
            options = base + (['--redis-recovery',str(receipt)] if receipt else [])
            child=subprocess.Popen(options,stdout=log,stderr=subprocess.STDOUT)
            return log
        def wait_writer(target, generation=None):
            group=run+'-redis-group'+('-'+generation if generation else '')
            c=Consumer({'bootstrap.servers':kafka,'group.id':group,'enable.auto.commit':False})
            try:
                deadline=monotonic()+90
                while monotonic()<deadline:
                    if child.poll() is not None: raise RuntimeError('Redis worker exited; inspect writer log')
                    positions={str(p.partition):p.offset for p in c.committed([TopicPartition(topics['clean'],p) for p in (0,1)],timeout=10)}
                    if positions==target: return
                    sleep(.2)
                raise TimeoutError('Redis consumer did not reach frozen end offsets')
            finally: c.close()
        def stop_writer():
            nonlocal child
            if child and child.poll() is None:
                child.terminate(); child.wait(timeout=20)
            child=None
        client.hset(f'rec:clock:{run}','replay_time_utc',(START+timedelta(seconds=5)).isoformat())
        log=start_writer('normal-writer'); wait_writer(clean_end); stop_writer(); log.close()
        expected=snapshot(client,run)
        async def first_request():
            from redis.asyncio import Redis as AsyncRedis
            async with AsyncRedis.from_url(redis_url,decode_responses=True) as online:
                value=await read_session_features(online,'2019-Oct.csv.gz:3','42','1',
                    (START+timedelta(seconds=5)).isoformat(),replay_run_id=run)
                assert len(value['current_events'])==3 and value['current_events'][-1]['event_id']==r0['event_id']
                assert set(value['purchase_history']['items'])=={'901'}
                assert value['user_batch']['features']=={'views_30d':4,'purchases_30d':1}
                assert '902' in {p['product_id'] for p in value['interest_products']}
                (OUTPUT/'first-request.json').write_text(json.dumps(value,indent=2),encoding='utf-8')
        asyncio.run(first_request())
        phase('freeze-producers-writer-and-wait-delta')
        # The controlled producer has finished and the writer is stopped. The ends
        # are recaptured and must remain unchanged while the two-input Delta job runs.
        assert ends(topics['clean'])==clean_end and ends(topics['behavior'])==behavior_end
        recovery=Args(run_id=run,refined_topic=topics['clean'],behavior_topic=topics['behavior'],
            boundary=json.dumps(clean_end),behavior_boundary=json.dumps(behavior_end),redis_url=redis_url,
            session_safety_ttl_seconds=600,batch_history=batch,replay_time=(START+timedelta(seconds=5)).isoformat(),
            prediction_topic=topics['prediction'],prediction_completed_offsets='{"0":0,"1":0}',
            prediction_input_calculator='libs.features.redis_purchase_inputs:calculate',
            prediction_input_version='data06-test',replay_prediction_permille=1000,kafka=kafka,
            feature_definition_version='1',interest_manifest=root/'interest-publication.json')
        recovery.recover_redis=OUTPUT/'too-early.json'
        try: restore(spark,recovery,root)
        except (ValueError,FileNotFoundError): pass
        else: raise AssertionError('Recovery must reject Delta before it catches up')
        assert snapshot(client,run)==expected and not recovery.recover_redis.exists()
        delta_worker(spark,args,root)
        assert ends(topics['clean'])==clean_end and ends(topics['behavior'])==behavior_end
        phase('erase-db0-features-and-restore-twice')
        # A screen action is held in the producer's durable local queue during
        # the pause, and sent with the same event ID after the recovery boundary.
        queued_purchase=web(3,browser,11,'purchase',user='web-42',product=222)
        (OUTPUT/'paused-web-queue.json').write_text(json.dumps(queued_purchase),encoding='utf-8')
        # Delete feature state only in this disposable Redis DB; keep replay clock.
        for key in list(client.scan_iter()):
            if key.startswith(('rec:feat:',f'data06:{run}:')): client.delete(key)
        for attempt in (1,2):
            recovery.recover_redis=OUTPUT/f'receipt-{attempt}.json'
            restore(spark,recovery,root)
            actual=snapshot(client,run)
            if actual != expected:
                differing=[k for k in set(expected)|set(actual) if expected.get(k)!=actual.get(k)]
                (OUTPUT/'mismatch.json').write_text(json.dumps({'keys':differing,'expected':expected,'actual':actual},indent=2))
                raise AssertionError(f'Restored Redis differs: {differing}')
        requests=[json.loads(r.value()) for r in read_snapshot(kafka,topics['prediction'], timeout=30)]
        first_requests=[r for r in requests if r['input_event_id']==r0['event_id']]
        assert len(first_requests)==3 and all(r['inputs']['sequence_actions']==3 for r in first_requests)
        receipt=json.loads(recovery.recover_redis.read_text())
        assert receipt['interest_snapshot_restored'] and receipt['batch_snapshot_pinned']
        assert client.hget('rec:feat:current_session:'+filtered,'session_id') is None
        phase('resume-direct-consumer-with-recovery-receipt')
        log=start_writer('resumed-writer',recovery.recover_redis)
        new_replay,new_purchase=wire(10,42,10),json.loads((OUTPUT/'paused-web-queue.json').read_text())
        client.hset(f'rec:clock:{run}','replay_time_utc',(START+timedelta(seconds=15)).isoformat())
        send([(0,new_replay),(1,new_purchase),(0,r0)])
        spark_decision_worker(spark,args,root)
        final_end=ends(topics['clean']); wait_writer(final_end,receipt['generation']); stop_writer(); log.close()
        delta_worker(spark,args,root)
        final=snapshot(client,run)
        replay_history=final['rec:feat:session:2019-Oct.csv.gz:3:events']
        assert [r['event_id'] for r in replay_history]==['2019-Oct.csv.gz:3','2019-Oct.csv.gz:4',r0['event_id'],new_replay['event_id']]
        web_session=next(r for r in first_clean if r['event_id']==w0['event_id'])['session_id']
        assert [r['event_id'] for r in final[f'rec:feat:session:{web_session}:events']]==[w0['event_id'],w1['event_id'],new_purchase['event_id']]
        assert set(final[f'rec:feat:browser:{browser}:purchased']['items'])=={'201','222'}
        raw=spark.read.format('delta').load(str(action_table(root,'raw')))
        clean=spark.read.format('delta').load(str(action_table(root,'refined')))
        assert raw.count()==sum(ends(topics['behavior']).values())==12
        assert clean.count()==sum(final_end.values())==12
        assert clean.select('origin_partition','origin_offset').distinct().count()==12
        assert clean.where("status='accepted'").count()==8
        report.update(bootstrap_rows=8,at_or_after_start_excluded=2,initial_open_sessions=3,
            restored_keys=len(expected),restores=2,redis_mismatches=0,
            prediction_seed_prefix_sequence=3,prediction_recovery_copies=2,
            frozen_behavior_end=behavior_end,frozen_clean_end=clean_end,final_clean_end=final_end,
            delta_raw_rows=12,delta_clean_rows=12,accepted_events=8,
            redis_missing=0,redis_duplicate_applications=0,delta_missing=0,delta_duplicate_positions=0,
            consumer='confluent-kafka direct Redis; Spark decision and Delta retained',
            spark_initial_sessions_continued=True,interest_original_publication_restored=True,
            original_batch_version_and_selection_restored=True,paused_web_queue_delivered=True)
        (OUTPUT/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('DATA06_RECOVERY_VERIFIED '+json.dumps(report),flush=True)
    finally:
        if child and child.poll() is None: child.terminate(); child.wait(timeout=20)
        client.close(); spark.stop()


if __name__=='__main__': main()
