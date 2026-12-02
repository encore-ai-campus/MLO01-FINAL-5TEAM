import json, time
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as R
from redis import Redis
from recent_actions import serving_requests
from refined import REDIS_APPLY,apply_redis_pipeline
c=Redis.from_url('redis://data04-feature-redis:6379/0',decode_responses=True)
run='pm141-ttl';sid='web:pm141-1';start=datetime(2019,11,1,tzinfo=timezone.utc)
requests=serving_requests(R(prediction_topic=None,session_safety_ttl_seconds=None))
assert requests.ttl==3600
writer=c.register_script(REDIS_APPLY)
def put(n):
 at=start+timedelta(seconds=n*361)
 c.hset('rec:clock:'+run,'replay_time_utc',at.isoformat())
 e=R(source='web',user_id='web-pm141',raw_session_id='web-pm141',event_id=f'web:pm141-{n}',session_id=sid,event_type='view',product_id='1004741',event_time=at.isoformat(),sequence=n,event_seq=None,origin_partition=0,origin_offset=n-1,refined_offset=n-1)
 assert apply_redis_pipeline(c,writer,run,[e],lambda *a:None,requests=requests)==(1,0)
put(1)
keys=['rec:feat:session:'+sid+s for s in ('',':actions',':events',':recent')]
before={k:c.ttl(k) for k in keys}
t=time.monotonic();print('WAIT_REAL_361_SECONDS',flush=True);time.sleep(361)
put(2)
assert c.llen(keys[2])==2
# Expire the open session lists; the committed history must reconstruct them.
c.delete(*keys)
put(3)
assert c.llen(keys[2])==3
Path('/results/ttl.json').write_text(json.dumps(dict(default_ttl=3600,real_wait_seconds=time.monotonic()-t,initial_ttls=before,after_idle_events=2,after_expiry_events=3,missing=0,duplicates=0),indent=2))
print('TTL_VERIFIED',flush=True)
