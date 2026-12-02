import asyncio,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as R
import numpy as np
from redis import Redis
from redis.asyncio import Redis as AR
from refined import REDIS_APPLY,apply_redis_pipeline
from online_session import read_session_inputs
from online_ranking import _state,_events
from reco.core import Event
from reco.team_replay import load_policy
from ml.rec_model.inference import request_team_candidates
from ml.rec_model.price_inputs.team_training import prepare_team_training_request

URL='redis://data04-feature-redis:6379/0'; RUN='pr150-local'; key='web-pr150';sid='web:pr150-1'
base=datetime(2019,11,18,tzinfo=timezone.utc)
client=Redis.from_url(URL,decode_responses=True)
# Dedicated test Redis. Do not clear any shared pipeline store.
client.flushdb()
apply=client.register_script(REDIS_APPLY)
config=load_policy(); catalog={i:dict(category='electronics.smartphone',brand='apple',price=100.,as_of=base-timedelta(days=1)) for i in range(1006000,1006110)}
for i in (1004741,1004739,1005160): catalog[i]=dict(category='electronics.smartphone',brand='apple',price=100.,as_of=base-timedelta(days=1))
relations={i:[(p,1.-j/200) for j,p in enumerate(range(1006000,1006110))] for i in (1004741,1004739,1005160)}
rows=[]
for j,(pid,meta) in enumerate(catalog.items()):
 rows.append((Event('catalog:'+str(j),int(base.timestamp())-86400,j,'catalog','web-other',pid,0,meta['category'],meta['brand'],meta['price'],'other'), 'catalog-session'))
results=[]
for n,pid in enumerate((1004741,1004739,1005160),1):
 at=base+timedelta(seconds=n)
 event=R(source='web',user_id='web-17',raw_session_id=key,event_id='web:pr150-'+str(n),session_id=sid,event_type='view',product_id=str(pid),event_time=at.isoformat(),sequence=n,event_seq=None,origin_partition=0,origin_offset=n-1,refined_offset=n-1)
 client.hset('rec:clock:'+RUN,'replay_time_utc',at.isoformat())
 assert apply_redis_pipeline(client,apply,RUN,[event],lambda *args:None,requests=R(ttl=600,publish=lambda *args:False))==(1,0)
 rows.append((Event(event.event_id,int(at.timestamp()),n,'web','web-17',pid,0,'electronics.smartphone','apple',100.,key),sid))
 payload=dict(raw_session_id=key,user_id='web-17',pending=False,last_action_position=dict(run_id=RUN,partition=0,offset=n-1),replay_status='replaying',replay_run_id=RUN,replay_at=at.isoformat(),page='detail',current_product_id=str(pid))
 async def read():
  async with AR.from_url(URL,decode_responses=True) as store:
   req=R(app=R(state=R(online_stores={0:store},feature_definition_version='v1')))
   return await read_session_inputs(req,payload,None)
 snapshot=asyncio.run(read())
 assert [r['product_id'] for r in snapshot['current_events']]==[1004741,1004739,1005160][:n]
 snapshot.update(catalog=catalog,purchase_popularity={})
 read_at=int(snapshot['feature_read_at'].timestamp())
 state=_state(config,snapshot,read_at); events=_events(snapshot,state,read_at)
 online=request_team_candidates(state,events[-1],relations,tuple(config['request_weights']),current_events=events,prior_interest=snapshot['team_prior_interest'],feature_read_at=read_at,user_purchases=snapshot['user_purchases'],browser_purchases=snapshot['browser_purchases'])
 _,offline=prepare_team_training_request(rows,event.event_id,config,relations,browser_purchases=(),interest_batches=(),feature_read_at=read_at)
 assert len(online['items'])==100
 assert online['items']==offline['items']
 np.testing.assert_array_equal(online['features'],offline['features'])
 results.append(dict(product_id=pid,event_count=len(events),candidate_count=len(online['items']),feature_shape=list(online['features'].shape),feature_mismatches=0,read_at=read_at,revision=snapshot['feature_revision'],event_ids=[e.event_id for e in events]))
report=dict(pr150_connection=results,keys=sorted(client.scan_iter('rec:feat:*')),old_prefix_keys=list(client.scan_iter('feat:*')),actual_de_writer=True,actual_pr150_reader=True,actual_model_candidates=True,catalog_and_relations='controlled fixture; no team PostgreSQL or trained ranking prediction')
Path('/results/verification.json').write_text(json.dumps(report,indent=2))
print(json.dumps(report),flush=True)
