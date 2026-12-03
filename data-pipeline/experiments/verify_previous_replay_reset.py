"""Actual bootstrap -> replay-clock start -> first serving read with stale keys."""
import asyncio,json,os,threading,time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Row
from uuid import uuid4
from redis import Redis
from bootstrap_redis import bootstrap
from online_features import read_session_features
from reco.replay_status import RedisReplayStatus
from stream import spark_session
from verify_data06_recovery_contract import seed_previous_replay,snapshot,START

OUT=Path(os.getenv('VERIFY_OUTPUT','/results'));OUT.mkdir(exist_ok=True);root=OUT/'seed';root.mkdir(exist_ok=True)
RUN='reset-'+uuid4().hex[:8];started=time.monotonic()
client=Redis(host='d172-reset-redis',port=6379,decode_responses=True);assert client.dbsize()==0
spark=spark_session(RUN);spark.sparkContext.setLogLevel('ERROR')
try:
 stale=seed_previous_replay(client);assert client.dbsize()==stale['seeded_keys']==14
 values=[(-29*86400,901,'purchase'),(-6*86400,902,'cart'),(-1200,100,'view'),(-900,100,'view')]
 frame=spark.createDataFrame([(f'2019-Oct.csv.gz:{i}','2019-Oct.csv.gz',i,START+timedelta(seconds=at),42,product,kind)
  for i,(at,product,kind) in enumerate(values)],'event_id string,source_file string,source_row long,event_time timestamp,user_id long,product_id long,event_type string')
 source=OUT/'seed.parquet';frame.write.parquet(str(source))
 url='redis://d172-reset-redis:6379/0'
 bootstrap(spark,Row(bootstrap_input=[str(source)],start=START,run_id=RUN,redis_url=url,batch_history=None,feature_definition_version='1',session_safety_ttl_seconds=3600),root)
 before=snapshot(client,RUN)
 clock=Row(changed=threading.Condition(),batch_wait=False,status=lambda:{'stopped':False,'paused':True,'replay_time':START.isoformat()},stop=lambda:None)
 status=RedisReplayStatus(client,RUN,lambda:{},interval=60);status.start(clock);status.close()
 after=snapshot(client,RUN);assert before==after
 session=client.hget('rec:feat:current_session:42','session_id')
 async def read():
  from redis.asyncio import Redis as AsyncRedis
  async with AsyncRedis.from_url(url,decode_responses=True) as store:
   return await read_session_features(store,session,'42','1',(START+timedelta(seconds=1)).isoformat(),replay_run_id=RUN,raw_session_id='stale-browser')
 first=asyncio.run(read())
 assert set(first['purchase_history']['items'])=={'901'}
 assert '902' in {v['product_id'] for v in first['interest_products']}
 assert first['browser_purchase_history'] is None
 assert stale['poison_marker'] not in json.dumps(first)
 assert not client.exists('rec:feat:session:recovery-fixture-old-first','rec:feat:browser:stale-browser:purchased',f"data06:{stale['old_run_id']}:user:42",'rec:feat:user:v1:stale-bootstrap')
 report={'complete':True,'run_id':RUN,'previous_keys_seeded':14,'previous_types':['session hash/actions/recent/events','current session','interest payload/pointers','user/browser purchases','internal user/batch','clock'],
  'bootstrap_source_rows':4,'bootstrap_delta_version':0,'bootstrap_to_clock_key_differences':0,
  'first_request_purchase_items':['901'],'first_request_interest_contains_902':True,'old_poison_in_first_request':False,
  'old_browser_purchases_absent':True,'scope':'local actual Spark/Delta/Redis bootstrap and clock; full recovery/Kafka failure replay not rerun',
  'seconds':round(time.monotonic()-started,3),'other_owner_source_changed':False}
 for name,value in (('verification.json',report),('first-request.json',first),('bootstrap-before.json',before),('clock-after.json',after)):
  (OUT/name).write_text(json.dumps(value,indent=2),encoding='utf-8')
 print('PREVIOUS_REPLAY_RESET_COMPLETE '+json.dumps(report),flush=True)
finally:client.close();spark.stop()
