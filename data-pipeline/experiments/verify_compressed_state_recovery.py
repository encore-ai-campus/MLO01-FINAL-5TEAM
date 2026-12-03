"""Real Delta-backed seed/serving restore and broker-ACKed prediction regression."""
import asyncio,json,time,os
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace as Row
from uuid import uuid4

from confluent_kafka.admin import NewTopic
from redis import Redis
from bootstrap_redis import seed_users
from recover_redis import restore_serving_keys,restore_current_sessions
from refined import REDIS_APPLY,apply_redis_pipeline,record_session_positions
from user_state_storage import load_user_state
from recent_actions import ConversionRequests
from tool_kafka import create_topics,read_snapshot
from stream import spark_session

OUT=Path(os.getenv('DATA04_RECOVERY_OUTPUT','/results'));OUT.mkdir(parents=True,exist_ok=True);root=OUT/'seed';root.mkdir(exist_ok=True)
START=datetime(2019,11,1,tzinfo=timezone.utc);RUN='state-'+uuid4().hex[:10]
spark=spark_session(RUN);spark.sparkContext.setLogLevel('ERROR')
client=Redis(host=os.getenv('DATA04_RECOVERY_REDIS_HOST','d170-state-delta-redis'),port=6379,decode_responses=True)
assert client.dbsize()==0,'Only a fresh dedicated Redis may be used'
topic=RUN+'-prediction';kafka='kafka-1:9092';started=time.monotonic()
report={'complete':False,'run_id':RUN,'source':'actual Delta seed and clean tables; independent small fixture','other_services_stopped':False}
def snapshot():
 result={}
 for key in sorted(client.scan_iter(count=1000)):
  if key.startswith('rec:clock:'):continue
  kind=client.type(key)
  if kind=='hash':value=client.hgetall(key)
  elif kind=='list':value=client.lrange(key,0,-1)
  else:value=load_user_state(client.get(key)) if key.startswith('data06:') else client.get(key)
  result[key]=value
 return result
def event(offset,seconds,*,partition=0,user='42',browser=None,kind='view',product=100,session='2019-Oct.csv.gz:1'):
 return Row(source='web' if browser else '2019-Nov.csv.gz',source_file=None if browser else '2019-Nov.csv.gz',
  source_row=None if browser else offset,event_seq=offset,event_id=f'web:{browser}:{offset}' if browser else f'2019-Nov.csv.gz:{offset}',
  sequence=offset+1,event_time=(START+timedelta(seconds=seconds)).isoformat(),replay_time_utc=(START+timedelta(seconds=seconds)).isoformat(),replay_run_id=RUN,
  user_id=user,raw_session_id=browser,user_session=browser,session_id=session,event_type=kind,product_id=product,
  origin_partition=partition,origin_offset=offset,refined_partition=partition,refined_offset=offset,status='accepted')
try:
 seed_rows=[('2019-Oct.csv.gz:0','2019-Oct.csv.gz',0,START-timedelta(days=29),'42',900,'purchase'),
            ('2019-Oct.csv.gz:1','2019-Oct.csv.gz',1,START-timedelta(minutes=30),'42',100,'view'),
            ('2019-Oct.csv.gz:2','2019-Oct.csv.gz',2,START-timedelta(seconds=60),'42',100,'view')]
 spark.createDataFrame(seed_rows,'event_id string,source string,event_seq long,event_time timestamp,user_id string,product_id long,event_type string').write.format('delta').save(str(root/'bootstrap_history'))
 events=[event(0,0),event(1,1800,kind='cart'),event(2,3601,session='2019-Nov.csv.gz:2'),
         event(0,30,partition=1,user=None,browser='web-A',kind='purchase',product=200,session='web:web-A:0'),
         event(1,40,partition=1,user='web-42',browser='web-A',session='web:web-A:0'),
         event(2,50,partition=1,user='web-42',browser='web-B',session='web:web-B:2')]
 schema='source string,source_file string,source_row long,event_seq long,event_id string,sequence long,event_time string,replay_time_utc string,replay_run_id string,user_id string,raw_session_id string,user_session string,session_id string,event_type string,product_id long,origin_partition int,origin_offset long,refined_partition int,refined_offset long,status string'
 spark.createDataFrame([vars(e) for e in events],schema).write.format('delta').save(str(OUT/'clean'))
 pinned=spark.read.format('delta').option('versionAsOf',0).load(str(OUT/'clean'))
 values=[Row(**row.asDict()) for row in pinned.orderBy('origin_partition','origin_offset').collect()]
 create_topics(kafka,[NewTopic(topic,2,3,config={'message.timestamp.type':'LogAppendTime','min.insync.replicas':'2'})])
 requests=ConversionRequests(Row(kafka=kafka,prediction_topic=topic,prediction_input_calculator='libs.features.redis_purchase_inputs:calculate',prediction_input_version='data04-memory',replay_prediction_permille=1000,session_safety_ttl_seconds=3600))
 client.hset(f'rec:clock:{RUN}','replay_time_utc',(START+timedelta(seconds=4000)).isoformat())
 restore_serving_keys(client,RUN,seed_users(spark,root),[],3600,START.isoformat())
 apply=client.register_script(REDIS_APPLY)
 assert apply_redis_pipeline(client,apply,RUN,values,lambda *args:None,requests=requests)==(len(values),0)
 record_session_positions(client,RUN,values,3600)
 expected=snapshot();(OUT/'before.json').write_text(json.dumps(expected,sort_keys=True,indent=2))
 positions={}
 for value in values:positions[value.raw_session_id or str(value.user_id)]=value
 requests_before=[json.loads(record.value()) for record in read_snapshot(kafka,topic,timeout=30)]
 expected_ids={e.event_id for e in values if e.event_type in ('view','cart') and e.raw_session_id!='web-A'}
 assert {p['input_event_id'] for p in requests_before}==expected_ids
 for attempt in (1,2):
  for key in list(client.scan_iter(count=1000)):
   if not key.startswith('rec:clock:'):client.delete(key)
  assert restore_serving_keys(client,RUN,seed_users(spark,root),iter(values),3600,START.isoformat())==len(values)
  restored={key.split(':user:',1)[1]:load_user_state(client.get(key)) for key in client.scan_iter(match=f'data06:{RUN}:user:*',count=1000)}
  restore_current_sessions(client,RUN,restored,positions,3600)
  actual=snapshot();(OUT/f'after-{attempt}.json').write_text(json.dumps(actual,sort_keys=True,indent=2))
  assert actual==expected, [key for key in set(actual)|set(expected) if actual.get(key)!=expected.get(key)]
 after_requests=list(read_snapshot(kafka,topic,timeout=30));assert len(after_requests)==len(requests_before)
 resumed=event(3,3602,kind='purchase',product=901,session='2019-Nov.csv.gz:2')
 first=apply_redis_pipeline(client,apply,RUN,[resumed],lambda *args:None,requests=requests)
 # Model the post-Redis-write/pre-consumer-commit crash: a new client/script sees the same message.
 second=apply_redis_pipeline(client,client.register_script(REDIS_APPLY),RUN,[resumed],lambda *args:None,requests=requests)
 assert first==(1,0) and second==(0,1)
 state=load_user_state(client.get(f'data06:{RUN}:user:42'))
 assert sum(row['event_id']==resumed.event_id for row in state['history'])==1
 assert set(json.loads(client.hget('rec:feat:user:42:purchased','items')))=={'900','901'}
 assert '200' in json.loads(client.hget('rec:feat:browser:web-A:purchased','items'))
 final_records=[json.loads(record.value()) for record in read_snapshot(kafka,topic,timeout=30)]
 assert len(final_records)==len(requests_before)==len({row['input_event_id'] for row in final_records})
 report.update(complete=True,delta_seed_rows=3,delta_clean_rows=len(values),delta_versions={'bootstrap_history':0,'clean':0},
  restored_twice=True,logical_key_differences=0,snapshot_keys=len(expected),
  predictions=len(final_records),prediction_missing=0,prediction_duplicate=0,
  first_resume_applied=list(first),same_message_after_restart=list(second),
  resumed_history_event_occurrences=1,redis_missing=0,redis_duplicate=0,
  exact_30_minute_session_preserved=True,new_session_after_30_minutes=True,anonymous_purchase_survived_login=True,
  test_scope='actual Delta and Kafka prediction ACK + Redis restore helpers; no driver/node crash or whole-day replay',
  seconds=round(time.monotonic()-started,3))
 (OUT/'verification.json').write_text(json.dumps(report,indent=2));print('STATE_RECOVERY_COMPLETE '+json.dumps(report),flush=True)
finally:
 client.close();spark.stop()
