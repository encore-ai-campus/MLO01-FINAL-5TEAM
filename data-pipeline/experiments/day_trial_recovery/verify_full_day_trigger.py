"""Prepare/publish/verify the identical 119,424-event day for each trigger trial."""
import argparse
import asyncio
from collections import Counter
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import unquote

import pyarrow.compute as pc
import pyarrow.parquet as pq
from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient,ConfigResource,NewTopic
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from reco.replay_parquet import events_in_order
from refined import next_user_state
from online_features import read_session_features
from feature_history import advance

KAFKA='192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092'
parser=argparse.ArgumentParser();parser.add_argument('mode',choices=('prepare','setup','warm','work','verify','ready'))
parser.add_argument('run');parser.add_argument('--redis-url',default='redis://127.0.0.1:16467/0')
parser.add_argument('--offline-audit',action='store_true',help='Audit stored ACKs/Delta only; never claim live Redis parity')
args=parser.parse_args()
run=args.run;release=Path('/state/releases')/run.rsplit('-case',1)[0]
case=Path('/state/split')/run;client=Redis.from_url(args.redis_url,decode_responses=True)
def write(path,data):path.write_text(json.dumps(data,indent=2,default=str),encoding='utf-8')
def utc(value):return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
def delta_rows(path,with_commits=False):
    active={};first={}
    for log in sorted((path/'_delta_log').glob('*.json')):
        entries=[json.loads(line) for line in log.read_text().splitlines()]
        commit=next((x['commitInfo']['timestamp'] for x in entries if 'commitInfo' in x),None)
        for entry in entries:
            if 'remove' in entry:active.pop(entry['remove']['path'],None)
            if 'add' in entry:
                name=entry['add']['path'];active[name]=entry['add']
                if with_commits:
                    for row in pq.read_table(path/unquote(name)).to_pylist():
                        first.setdefault(row['feature_revision'],{'committed_ms':commit,'version':int(log.stem)})
    rows=[row for name in active for row in pq.read_table(path/unquote(name)).to_pylist()]
    return rows,first
def stats(values):
    values=sorted(values)
    def q(p):
        at=(len(values)-1)*p;lo=int(at);hi=min(lo+1,len(values)-1)
        return round(values[lo]+(values[hi]-values[lo])*(at-lo),3) if values else None
    return {'n':len(values),'p50_ms':q(.5),'p95_ms':q(.95),'p99_ms':q(.99),'max_ms':max(values) if values else None,
            'negative_values':sum(v<0 for v in values)}

if args.mode=='prepare':
    folder=release/'input';folder.mkdir(exist_ok=False)
    table=pq.read_table('/state/releases/vm6h-e6c181079555/input/2019-Nov-sample.parquet')
    start,end,warm=map(datetime.fromisoformat,('2019-11-17T00:00:00+00:00','2019-11-18T00:00:00+00:00','2019-11-16T23:00:00+00:00'))
    measured=table.filter(pc.and_(pc.greater_equal(table['event_time'],start),pc.less(table['event_time'],end)))
    warmed=table.filter(pc.and_(pc.greater_equal(table['event_time'],warm),pc.less(table['event_time'],start))).slice(0,20)
    assert measured.num_rows==119424 and warmed.num_rows==20,(measured.num_rows,warmed.num_rows)
    for name,data in [('warm',warmed),('work',measured)]:pq.write_table(data,folder/(name+'.parquet'))
    write(folder/'manifest.json',{'source':'actual common 2% November Parquet','window_start':start.isoformat(),
        'window_end_exclusive':end.isoformat(),'events':measured.num_rows,'warmup':20,'speed':10,
        'sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob('*.parquet')}})
elif args.mode=='setup':
    if client.dbsize():raise ValueError('Dedicated Redis must be empty at the beginning of a comparison case')
    admin=AdminClient({'bootstrap.servers':KAFKA});configs={'message.timestamp.type':'LogAppendTime','min.insync.replicas':'2'}
    names=[run+'-'+kind for kind in ('actions','refined','predictions')]
    for future in admin.create_topics([NewTopic(name,6,3,config=configs) for name in names]).values():future.result()
    settings={}
    for name in names:
        resource=ConfigResource(ConfigResource.Type.TOPIC,name)
        values=admin.describe_configs([resource])[resource].result()
        actual={key:values[key].value for key in configs};assert actual==configs
        metadata=admin.list_topics(name,timeout=15).topics[name]
        assert all(len(p.replicas)==3 and len(p.isrs)>=2 for p in metadata.partitions.values())
        settings[name]={'config':actual,'partitions':6,'replication':3,'isr':{str(p.id):len(p.isrs) for p in metadata.partitions.values()}}
    write(case/'topic-settings.json',settings)
elif args.mode=='ready':
    from delta.tables import DeltaTable
    from feature_history import HISTORY_SCHEMA
    from stream import spark_session
    from redis_recovery_ready import verify_and_publish
    spark=spark_session(run+'-ready')
    try:
        assert spark.version=='4.2.0', spark.version
        from spark_memory import LIMITS
        metadata={key:spark.sparkContext.getConf().get(key) for key in LIMITS}
        assert metadata['spark.databricks.delta.maxSnapshotLineageLength']=='10'
        assert metadata['spark.sql.ui.retainedExecutions']=='20'
        write(case/'driver-metadata-profile.json',metadata)
        target=case/'feature_history'
        spark.createDataFrame([],HISTORY_SCHEMA).write.format('delta').mode('errorifexists').save(str(target))
        assert spark.read.format('delta').load(str(target)).count()==0
        version=int(DeltaTable.forPath(spark,str(target)).history(1).first().version)
        manifest={'db':0,'run_id':run,'replay_run_id':run,'writers_paused':True,
          'redis_server_run_id':client.info('server')['run_id'],
          'checkpoint':__import__('os').environ['DATA06_CHECKPOINT_ROOT'],
          'delta_versions':{'feature_history':version},'behavior_boundary':{str(n):0 for n in range(6)},
          'batch_publication_manifest':str(case/'initial-batch.json'),'expected':{},
          'empty_snapshot_verified':True,'feature_history_rows':0}
        write(case/'initial-batch.json',{'path':str(target),'version':version})
        write(case/'initial-manifest.json',manifest)
        write(case/'initial-ready.json',verify_and_publish(client,manifest))
    finally:spark.stop()
elif args.mode in ('warm','work'):
    source=release/'input'/(args.mode+'.parquet');events=list(events_in_order(source));received=[];errors=[]
    producer=Producer({'bootstrap.servers':KAFKA,'acks':'all','enable.idempotence':True,
                       'partitioner':'murmur2_random','linger.ms':5,'delivery.timeout.ms':30000,
                       'allow.auto.create.topics':False})
    anchor=events[0]['event_time'].timestamp();started=time.monotonic();wall_start=time.time_ns()//1_000_000
    for event in events:
        if args.mode=='work':
            due=started+(event['event_time'].timestamp()-anchor)/10
            while True:
                remaining=due-time.monotonic()
                if remaining<=0:break
                time.sleep(min(.02,remaining))
        at=event['event_time'].isoformat();user=str(event['user_id'])
        client.hset(f'rec:clock:{run}',mapping={'replay_time_utc':at})
        payload={**event,'event_time':at,'replay_run_id':run,'replay_time_utc':at}
        def delivered(error,message,event_id=event['event_id']):
            if error:errors.append(str(error))
            else:received.append({'event_id':event_id,'partition':message.partition(),'offset':message.offset(),'broker_ms':message.timestamp()[1]})
        producer.produce(run+'-actions',key=user,value=json.dumps(payload),on_delivery=delivered);producer.poll(0)
    assert producer.flush(30)==0 and not errors and len(received)==len(events)
    write(case/(args.mode+'-receipts.json'),{'events':received,'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'producer_start_ms':wall_start,'producer_end_ms':time.time_ns()//1_000_000,'speed':10 if args.mode=='work' else 'warmup-unpaced'})
elif args.mode=='verify':
    measured=json.loads((case/'work-receipts.json').read_text());warm=json.loads((case/'warm-receipts.json').read_text())
    ids={r['event_id'] for r in measured['events']};all_ids=ids|{r['event_id'] for r in warm['events']}
    expected=len(ids);total=len(all_ids)
    from recovery_receipts import canonical_receipts
    consumed,_=delta_rows(case/'raw')
    canonical,receipt_audit=canonical_receipts(consumed,measured['events']+warm['events'])
    original={(r['partition'],r['offset']):r for r in canonical}
    raw,_=delta_rows(case/'bronze_behavior');silver,_=delta_rows(case/'silver_behavior');history,commits=delta_rows(case/'feature_history',True)
    compatibility,_=delta_rows(case/'refined')
    assert all(len(table)==len(original) and {r['event_id'] for r in table}==all_ids for table in (raw,silver))
    passed_ids={row['event_id'] for row in silver if row['judge_result']=='passed'}
    eligible_ids=ids & passed_ids
    assert len(history)==len(passed_ids) and {r['event_id'] for r in history}==passed_ids
    assert {(r['behavior_partition'],r['behavior_offset']) for r in silver}==set(original)
    point_map={};latency_map={};physical_acks=Counter()
    for line in (case/'vm-logs/redis.log').read_text().splitlines():
        if line.startswith('DATA06_REDIS_APPLIED '):
            for p,o,broker,acked in json.loads(line.split(' ',1)[1]):
                point_map[(p,o)]=acked;physical_acks[(p,o)]+=1
        if line.startswith('DATA06_LATENCY '):
            row=json.loads(line.split(' ',1)[1]);latency_map.setdefault(row[0],[]).append(row)
    # Join by original partition+offset; broker timestamps can legitimately repeat.
    origins={(r['behavior_partition'],r['behavior_offset']):r for r in silver}
    applied=Counter()
    states={}
    if args.offline_audit:
        applied.update(original[position]['event_id'] for position in physical_acks)
    else:
        for key in client.scan_iter(match=f'data06:{run}:user:*'):
            state=__import__('user_state_storage').load_user_state(client.get(key));states[key.rsplit(':',1)[1]]=state
            applied.update(row['event_id'] for row in state['history'])
    assert applied==Counter({event:1 for event in passed_ids})
    assert len(physical_acks)==len(passed_ids) and all(n==1 for n in physical_acks.values()), physical_acks.most_common(3)
    cases=[]
    for (partition,offset),receipt in original.items():
        if receipt['event_id'] not in eligible_ids or origins[(partition,offset)]['judge_result']!='passed':continue
        row=origins[(partition,offset)];acked=point_map[(partition,offset)]
        revision=f'{run}:{partition}:{offset}';committed=commits[revision]['committed_ms']
        cases.append({'event_id':receipt['event_id'],'partition':partition,'offset':offset,'feature_revision':revision,
            'broker_ms':receipt['broker_ms'],'decision_ms':int(row['judged_worker_done_at_ms']) if row.get('judged_worker_done_at_ms') else None,
            'redis_ack_ms':acked,'delta_commit_ms':committed,'kafka_to_redis_ms':acked-receipt['broker_ms'],
            'redis_to_delta_ready_ms':max(0,committed-acked),'kafka_to_delta_ms':committed-receipt['broker_ms']})
    # The existing Redis log has per-message segment samples in application order.
    latency=[]
    measured_brokers=Counter(r['broker_ms'] for r in canonical if r['event_id'] in eligible_ids)
    for line in (case/'vm-logs/redis.log').read_text().splitlines():
        if line.startswith('DATA06_LATENCY '):
            point=json.loads(line.split(' ',1)[1])
            # Warmup was fully drained before timed input, so broker timestamp sets do not overlap.
            if point[0] in measured_brokers:latency.append(point)
    assert len(latency)==len(eligible_ids) and len(cases)==len(eligible_ids)
    reference={};feature_states={}
    for row in sorted(compatibility,key=lambda r:(r['origin_partition'],r['origin_offset'])):
        if row['status']!='accepted':continue
        user=str(row['user_id']);at=utc(row['event_time']).isoformat() if isinstance(row['event_time'],datetime) else row['event_time']
        event=SimpleNamespace(**{**row,'user_id':user,'event_time':at})
        reference[user]=next_user_state(reference.get(user,{}),event)
    assert all(reference[user]['features']==state['features'] for user,state in states.items())
    for row in sorted(silver,key=lambda r:(r['behavior_partition'],r['behavior_offset'])):
        if row['judge_result']!='passed':continue
        identity=(row['replay_run_id'],row['session_id'])
        feature_states[identity]=advance(feature_states.get(identity,{}),row,'1',{},1800000,run)
    actual_history={r['feature_revision']:r for r in history}
    # Compare every per-event canonical snapshot through the shared incremental calculator.
    recomputed={};feature_differences=[]
    for row in sorted(silver,key=lambda r:(r['behavior_partition'],r['behavior_offset'])):
        if row['judge_result']!='passed':continue
        identity=(row['replay_run_id'],row['session_id']);calculated=advance(recomputed.get(identity,{}),row,'1',{},1800000,run)
        recomputed[identity]=calculated;actual=actual_history[calculated['feature_revision']]
        if calculated!=actual:feature_differences.append(calculated['feature_revision'])
    assert not feature_differences,feature_differences[:3]
    public_checks=[]
    async def reads():
        async with AsyncRedis.from_url(args.redis_url,decode_responses=True) as online:
            for user in [u for u in sorted(states) if client.exists('rec:feat:session:' + states[u]['features']['session_start_event_id'])][:20]:
                state=states[user];sid=state['features']['session_start_event_id']
                value=await read_session_features(online,sid,user,'1',client.hget(f'rec:clock:{run}','replay_time_utc'),replay_run_id=run)
                expected=[r['event_id'] for r in reference[user]['history'] if r['session_start_event_id']==sid]
                assert value['session']['features']==state['features'] and [r['event_id'] for r in value['current_events']]==expected
                public_checks.append({'user_id':user,'feature_revision':value['session']['feature_revision'],'equal':True})
    if not args.offline_audit:asyncio.run(reads())
    sync=stats([row['redis_to_delta_ready_ms'] for row in cases]);sync.update(within_60_seconds=sum(row['redis_to_delta_ready_ms']<=60000 for row in cases),required=len(eligible_ids))
    decision_counts=dict(Counter(row['judge_result'] for row in silver if row['event_id'] in ids))
    report={'run_id':run,'complete':True,'live_redis_verified':not args.offline_audit,
        'normal_comparison_qualified':not args.offline_audit and not measured.get('recovered',False),'measured_events':expected,'applied_measured_events':len(eligible_ids),
        'decision_counts':decision_counts,'receipt_audit':receipt_audit,
        'excluded_event_types':dict(Counter(row['event_type'] for row in silver if row['event_id'] in ids and row['judge_result']!='passed')),
        'latency_population':'passed measured events only; late/duplicate/schema_error counts reported separately',
        'warmup_events':20,'freshness_within_3s':sum(r['kafka_to_redis_ms']<=3000 for r in cases)/expected,'input_sha256':measured['source_sha256'],
        'prediction_requests_enabled':True,'replay_prediction_permille':100,'sqlite_progress_used':False,
        'producer_partitioner':'murmur2_random (same as production replay user-key routing)',
        'latency':{'kafka_to_redis':stats([r['kafka_to_redis_ms'] for r in cases]),
            'action_to_decision':stats([b-a for a,b,c,d in latency]),'decision_to_clean':stats([c-b for a,b,c,d in latency]),
            'clean_to_redis':stats([d-c for a,b,c,d in latency]),'kafka_to_delta':stats([r['kafka_to_delta_ms'] for r in cases]),'redis_to_delta':sync},
        'targets':{'T_LAT_02_p95_3s':stats([r['kafka_to_redis_ms'] for r in cases])['p95_ms']<=3000,
            'p99_5s':stats([r['kafka_to_redis_ms'] for r in cases])['p99_ms']<=5000,
            'T_SYNC_01_all_60s':sync['within_60_seconds']==len(eligible_ids)},
        'integrity':{'redis_missing':len(passed_ids-set(applied)),'redis_duplicate_applications':sum(max(0,n-1) for n in applied.values()),'delta_missing':0,'delta_duplicate_positions':0,
            'intentionally_not_featured':len(all_ids-passed_ids),'all_source_decisions_persisted':True,
            'source_unique_event_ids':len(all_ids),'source_duplicate_deliveries':len(original)-len(all_ids),'raw_rows':len(raw),'silver_rows':len(silver),'feature_history_rows':len(history),'per_event_feature_differences':0,
            'public_samples_equal':len(public_checks) if not args.offline_audit else None,
            'all_user_state_features_equal':True if not args.offline_audit else None},
        'scope':'full day common 2% sample, 119424 events, sequential trigger comparison; not full-population/2000eps qualification',
        'clock_note':'broker timestamps and ACK/Delta host clocks; skew not separately calibrated; negative segment counts shown'}
    prefix='offline-' if args.offline_audit else ''
    from recovery_decisions import unique_source_decisions
    physical_decisions=[{'event_id':row['event_id'],'judge_result':row['judge_result'],
        'session_id':row['session_id'],'behavior_partition':row['behavior_partition'],
        'behavior_offset':row['behavior_offset']} for row in silver if row['event_id'] in ids]
    write(case/(prefix+'physical-decision-events.json'),physical_decisions)
    write(case/(prefix+'decision-events.json'),unique_source_decisions(physical_decisions))
    write(case/(prefix+'timing-events.json'),cases);write(case/(prefix+'public-samples.json'),public_checks);write(case/(prefix+'verification.json'),report)
    print(json.dumps(report))
client.close()
