import json
from pathlib import Path
from datetime import datetime,timezone
from types import SimpleNamespace as R
from redis import Redis
from online_features.daily_interest import publish
from recover_redis import restore_interest_snapshots
c=Redis.from_url('redis://pm141-recovery-redis:6379/1',decode_responses=True)
run='previous-test';c.hset('rec:clock:'+run,'replay_time_utc','2019-11-03T00:00:00Z')
def rows(day,item):
 return [R(user_id='17',items=[R(product_id=item,parts=[R(owner='',views=1,carts=1,last=R(at=datetime(2019,11,day,tzinfo=timezone.utc),partition=0,offset=day,event_type='cart'))])])]
old={'replay_run_id':run,'definition_version':'prev1','cutoff':'2019-11-01T00:00:00.000Z','available_at':'2019-11-01T00:01:00Z','generation':'old'}
new={'replay_run_id':run,'definition_version':'prev1','cutoff':'2019-11-02T00:00:00.000Z','available_at':'2019-11-02T00:01:00Z','generation':'new','previous':old}
oldrows,newrows=rows(1,1004741),rows(2,1004739)
restore_interest_snapshots(c,run,new,newrows,oldrows)
keys=['rec:feat:interest:vprev1','rec:feat:interest:vprev1:previous','rec:feat:user:17:interest7d']
before={k:c.dump(k) for k in keys}
c.delete(*keys)
restore_interest_snapshots(c,run,new,newrows,oldrows)
assert before=={k:c.dump(k) for k in keys}
assert c.hget(keys[1],'_generation')=='old' and c.hget(keys[0],'_generation')=='new'
Path('/results/previous.json').write_text(json.dumps(dict(previous_generation='old',current_generation='new',restore_mismatches=0,keys=len(keys)),indent=2))
print('PREVIOUS_OK',flush=True)
