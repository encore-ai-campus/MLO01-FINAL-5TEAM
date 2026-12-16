"""Phased real-Kafka verification of a hard exit after ACK, before Spark batch commit.

Run only against this test's isolated Redis and fresh topic/checkpoint namespace.
The VM controller invokes phases in separate driver containers.
"""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
from time import monotonic, sleep, time

from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from recovery_fixtures import replay_event, replay_prefix, web_event
from tool_kafka import acknowledged_producer, create_topics, read_snapshot, send_record

p = argparse.ArgumentParser()
p.add_argument('mode', choices=('prepare', 'initialize', 'suffix', 'tail', 'storage', 'decision', 'crash', 'capture-failed',
                               'capture-resumed', 'delta', 'final'))
p.add_argument('--run', required=True)
p.add_argument('--kafka', required=True)
p.add_argument('--redis', required=True)
p.add_argument('--output', required=True)
args = p.parse_args()
out = Path(args.output)
out.mkdir(parents=True, exist_ok=True)
root = Path('/state/split') / args.run
root.mkdir(parents=True, exist_ok=True)
raw, clean = args.run + '-behavior', args.run + '-clean'
checkpoint = root / 'decision-spark-checkpoint'
active_spark = None


def dump(name, value):
    (out / name).write_text(json.dumps(value, indent=2, default=str), encoding='utf-8')


def commits():
    if os.getenv('DATA06_CHECKPOINT_ROOT', '').startswith('s3a://'):
        from checkpoint_paths import checkpoint_location, checkpoint_child, checkpoint_exists, checkpoint_names
        location = checkpoint_child(checkpoint_location(root, 'decision-spark-checkpoint'), 'commits')
        if not checkpoint_exists(active_spark, location):
            return []
        return sorted(int(name) for name in checkpoint_names(active_spark, location) if name.isdecimal())
    path = checkpoint / 'commits'
    return sorted(int(p.name) for p in path.iterdir() if p.name.isdecimal()) if path.exists() else []


def published():
    path = out / 'published.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else []


def fixtures(phase):
    prefix = replay_prefix(args.run)
    w0, w1 = web_event(args.run, 1, 0), web_event(args.run, 2, 1, 'cart')
    r5, w4 = replay_event(args.run, 5, 71, 2, 55, 'cart'), web_event(args.run, 4, 2)
    if phase == 'prepare':
        return [(part, event, 'accepted') for part, event in prefix] + [(1,w0,'accepted'),(1,w1,'accepted')]
    if phase == 'suffix':
        return [(0,prefix[0][1],'duplicate'), (0,replay_event(args.run,4,71,-2),'late'),(0,r5,'accepted'),
                (1,w0,'duplicate'),(1,web_event(args.run,3,-2),'late'),(1,w4,'accepted')]
    return [(0,r5,'duplicate'),(0,replay_event(args.run,6,71,3,56),'accepted'),
            (1,w4,'duplicate'),(1,web_event(args.run,5,3),'accepted')]


def send_phase():
    if args.mode == 'prepare':
        create_topics(args.kafka, [NewTopic(name,2,3,config={
            'message.timestamp.type':'LogAppendTime','min.insync.replicas':'2'}) for name in (raw,clean)])
        admin = AdminClient({'bootstrap.servers':args.kafka})
        deadline = monotonic()+30
        while True:
            meta = admin.list_topics(timeout=10)
            if all(name in meta.topics and not meta.topics[name].error and
                   len(meta.topics[name].partitions)==2 and all(p.leader>=0 and len(p.isrs)>=2
                   for p in meta.topics[name].partitions.values()) for name in (raw,clean)):
                break
            if monotonic() >= deadline: raise TimeoutError('Topic leaders/ISR not ready')
            sleep(.2)
    rows = published()
    with acknowledged_producer(args.kafka) as producer:
        for part, event, expected in fixtures(args.mode):
            key = event['raw_session_id'] if event['source']=='web' else event['user_id']
            ack = send_record(producer,raw,key=key.encode(),value=json.dumps(event).encode(),partition=part,timeout=30)
            rows.append({'partition':ack.partition(),'offset':ack.offset(),'expected':expected,'event':event})
    dump('published.json', rows)
    print('PUBLISHED ' + str(len(rows)), flush=True)


def wire_rows():
    return [json.loads(record.value()) for record in read_snapshot(args.kafka, clean, timeout=30)]


def wait_redis():
    client = Consumer({'bootstrap.servers':args.kafka,'group.id':args.run+'-redis-group','enable.auto.commit':False})
    try:
        deadline = monotonic()+90
        while monotonic()<deadline:
            target={p:client.get_watermark_offsets(TopicPartition(clean,p),timeout=10)[1] for p in (0,1)}
            current={p.partition:p.offset for p in client.committed([TopicPartition(clean,p) for p in (0,1)],timeout=10)}
            if current==target:return {str(p):v for p,v in current.items()}
            sleep(.2)
        raise TimeoutError('Redis did not reach clean topic end')
    finally:client.close()


def redis_history():
    from redis import Redis
    with Redis.from_url(args.redis,decode_responses=True) as client:
        from user_state_storage import load_user_state
        states={key:load_user_state(client.get(key)) for key in client.scan_iter(match=f'data06:{args.run}:user:*')}
    actual=Counter(item['event_id'] for value in states.values() for item in value['history'])
    expected=Counter(row['event']['event_id'] for row in published() if row['expected']=='accepted')
    assert actual==expected and all(count==1 for count in actual.values()), (actual,expected)
    assert sum(row['features']['event_count'] for row in states.values())==sum(expected.values())
    return states


def capture():
    positions=wait_redis()
    rows=wire_rows()
    grouped=defaultdict(list)
    expected={(r['partition'],r['offset']):r for r in published()}
    for row in rows:
        key=row['origin_partition'],row['origin_offset']
        assert key in expected and row['status']==expected[key]['expected'], row
        assert row['schema_version']=='2'
        grouped[key].append(row)
    assert set(grouped)==set(expected)
    changed=0
    for copies in grouped.values():
        normalized=[{k:v for k,v in row.items() if k!='decision_ms'} for row in copies]
        changed+=any(value!=normalized[0] for value in normalized[1:])
    assert changed==0
    state=redis_history()
    if args.mode=='capture-failed':
        marker=json.loads((out/'crash-after-ack.json').read_text())
        assert marker['batch'] not in commits(), (marker,commits())
        assert len(rows)==12 and len(grouped)==12 and commits()==[0]
    else:
        assert len(rows)==18 and sum(len(v)>1 for v in grouped.values())==6
        assert commits()==[0,1]
        before=json.loads((out/'redis-capture-failed.json').read_text())
        for key, value in state.items():
            assert value['features']==before[key]['features'] and value['history']==before[key]['history']
    dump('redis-'+args.mode+'.json',state)
    dump(args.mode+'.json',{'physical_clean_rows':len(rows),'unique_origins':len(grouped),
        'copy_positions':sum(len(v)>1 for v in grouped.values()),'changed_decisions':changed,
        'commits':commits(),'redis_committed_offsets':positions,'history_events':sum(len(r['history']) for r in state.values()),
        'checkpoint':os.getenv('DATA06_CHECKPOINT_ROOT', str(checkpoint)),
        'host':os.environ.get('VERIFY_DRIVER_HOST', os.uname().nodename),'captured_at':time()})


if args.mode in ('prepare','suffix','tail'):
    send_phase()
elif args.mode.startswith('capture-'):
    if os.getenv('DATA06_CHECKPOINT_ROOT', '').startswith('s3a://'):
        from stream import spark_session
        active_spark = spark_session('data08-'+args.mode+'-'+args.run)
        try:
            capture()
        finally:
            active_spark.stop()
    else:
        capture()
else:
    import refined
    from stream import spark_session
    from types import SimpleNamespace as Args
    spark=spark_session('data08-'+args.mode+'-'+args.run)
    active_spark = spark
    options=Args(stage='decision',run_id=args.run,topic=raw,refined_topic=clean,kafka=args.kafka,
        allowed_lateness_seconds=60,judge_run_id=args.run+'-judge',live_action_clock=False,
        decision_id_retention_seconds=10800,decision_publisher='driver',decision_trim_shuffle_payload=False,
        decision_state_partitions=2,decision_changelog=False,decision_collection='collect',
        decision_cache_last_order=False,decision_owner_buckets=1024,benchmark_progress=True,
        fail='',fail_decision_after_batch=0,continuous=False,trigger='1 second',batch_size=1000,
        delta_batch_size=4000,feature_version='1',feature_price_bands={},feature_dwell_cap_ms=1800000)
    if args.mode=='crash':
        original=refined.publish_decisions
        def publish_then_exit(spark,args,producer,outgoing):
            original(spark,args,producer,outgoing)
            dump('crash-after-ack.json',{'batch':1,'commits_before_exit':commits(),
                'acked_records':len(outgoing),'exit_code':93,'at':time(),
                'reason':'hard process exit after successful Kafka ACK and before foreachBatch return'})
            print('HARD_EXIT_AFTER_ACK_BEFORE_COMMIT',flush=True)
            os._exit(93)
        refined.publish_decisions=publish_then_exit
    try:
        if args.mode == 'initialize':
            from delta.tables import DeltaTable
            from feature_history import HISTORY_SCHEMA
            from redis_connection import connect_redis
            from redis_recovery_ready import verify_and_publish
            target = root / 'gold_session_feature'
            spark.createDataFrame([], HISTORY_SCHEMA).write.format('delta').mode('errorifexists').save(str(target))
            table = spark.read.format('delta').load(str(target))
            assert table.count() == 0
            version = int(DeltaTable.forPath(spark, str(target)).history(1).first().version)
            with connect_redis(args.redis, db=0) as client:
                manifest = {'db': 0, 'run_id': args.run, 'replay_run_id': args.run, 'writers_paused': True,
                    'redis_server_run_id': client.info('server')['run_id'],
                    'checkpoint': os.getenv('DATA06_CHECKPOINT_ROOT', str(checkpoint)),
                    'delta_versions': {'gold_session_feature': version}, 'behavior_boundary': {'0': 0, '1': 0},
                    'batch_publication_manifest': str(out / 'initial-batch.json'), 'expected': {},
                    'empty_snapshot_verified': True, 'feature_history_rows': 0}
                dump('initial-batch.json', {'gold_session_feature': str(target), 'version': version})
                dump('initial-manifest.json', manifest)
                dump('initial-ready.json', verify_and_publish(client, manifest))
        elif args.mode == 'storage':
            from checkpoint_paths import checkpoint_location, checkpoint_child, checkpoint_text
            location=checkpoint_location(root,'decision-spark-checkpoint')
            jvm=spark.sparkContext._jvm
            config=spark.sparkContext._jsc.hadoopConfiguration()
            providers=jvm.org.apache.hadoop.security.alias.CredentialProviderFactory.getProviders(config)
            aliases=sorted({str(alias) for provider in providers for alias in provider.getAliases()})
            assert {'fs.s3a.access.key','fs.s3a.secret.key'} <= set(aliases)
            path=jvm.org.apache.hadoop.fs.Path(str(location)+'/storage-probe-'+os.environ.get('VERIFY_DRIVER_HOST','unknown'))
            fs=path.getFileSystem(config)
            writer=fs.create(path,False)
            try:writer.writeUTF('data08-storage-probe-'+args.run)
            finally:writer.close()
            reader=fs.open(path)
            try:assert reader.readUTF()=='data08-storage-probe-'+args.run
            finally:reader.close()
            outside=jvm.org.apache.hadoop.fs.Path('s3a://team5-shop-test/checkpoints/data08-crossvm-denied/'+args.run)
            denied=False
            try:
                fs.listStatus(outside)
            except Exception as error:
                denied='403' in str(error) and ('Forbidden' in str(error) or 'AccessDenied' in str(error))
            assert denied, 'Outside-prefix lookup must remain denied'
            dump('storage-'+os.environ.get('VERIFY_DRIVER_HOST','unknown')+'.json',{
                'host':os.environ.get('VERIFY_DRIVER_HOST'),'spark_version':spark.version,
                'hadoop_version':jvm.org.apache.hadoop.util.VersionInfo.getVersion(),
                'java_version':jvm.java.lang.System.getProperty('java.version'),
                'credential_aliases_present':True,'s3a_write_read_equal':True,'outside_prefix_lookup_denied':True,
                'checkpoint':location,
                'provider_path':config.get('hadoop.security.credential.provider.path')})
        elif args.mode in ('decision','crash'):
            refined.spark_decision_worker(spark,options,root)
            from checkpoint_paths import checkpoint_location, checkpoint_child, checkpoint_text
            location=checkpoint_location(root,'decision-spark-checkpoint')
            metadata=checkpoint_text(spark,checkpoint_child(location,'metadata'))
            dump('driver-'+os.environ.get('VERIFY_PHASE',args.mode)+'.json',{
                'host':os.environ.get('VERIFY_DRIVER_HOST'),'application_id':spark.sparkContext.applicationId,
                'checkpoint':str(location),'query_metadata':json.loads(metadata),'commits':commits()})
        elif args.mode=='delta':
            options.stage='delta';refined.delta_worker(spark,options,root)
        else:
            positions=wait_redis();states=redis_history();rows=wire_rows()
            groups=defaultdict(list)
            for row in rows:groups[(row['origin_partition'],row['origin_offset'])].append(row)
            assert len(rows)==22 and len(groups)==16
            statuses=Counter(copies[0]['status'] for copies in groups.values())
            assert statuses==Counter(accepted=10,duplicate=4,late=2), statuses
            for copies in groups.values():
                assert all({k:v for k,v in row.items() if k!='decision_ms'}==
                           {k:v for k,v in copies[0].items() if k!='decision_ms'} for row in copies)
            counts={}
            for name in ('bronze_behavior','silver_behavior','gold_session_feature'):
                frame=spark.read.format('delta').load(str(root/name));counts[name]=frame.count()
            silver=spark.read.format('delta').load(str(root/'silver_behavior'))
            assert counts=={'bronze_behavior':16,'silver_behavior':16,'gold_session_feature':10},counts
            assert silver.select('behavior_partition','behavior_offset').distinct().count()==16
            dump('clean-physical-rows.json',rows)
            dump('redis-final.json',states)
            dump('verification.json',{'complete':True,'scope':'same VM, separate driver containers; shared NFS, not RustFS',
                'run_id':args.run,'schema_version':'2','partitions':2,'fixture_shared_with_data07':True,
                'statuses':dict(statuses),'physical_clean_rows':22,'unique_origin_positions':16,
                'duplicate_copy_positions':6,'decision_mismatches':0,'redis_applied_unique':10,
                'redis_missing':0,'redis_duplicate_applications':0,'delta_counts':counts,
                'delta_missing':0,'delta_duplicate_original_positions':0,'checkpoint_commits':commits(),
                'redis_committed_offsets':positions,'other_vm_restart_tested':False,'rustfs_checkpoint_tested':False})
    finally:spark.stop()
