"""Opt-in local integration probe. Use a disposable Redis sharing loopback only."""
import json, time, tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
import redis
from pyspark.sql import SparkSession
from delta.tables import DeltaTable
from feedback import write_feedback
from delta_contract import feedback_rows
from bandit_counts import demo_snapshots, delta_rows, replay_key

s=(SparkSession.builder.master('local[2]').appName('isolated-bandit')
   .config('spark.sql.session.timeZone','UTC').config('spark.ui.enabled','false')
   .config('spark.sql.shuffle.partitions','2').config('spark.databricks.delta.snapshotPartitions','1')
   .config('spark.sql.extensions','io.delta.sql.DeltaSparkSessionExtension')
   .config('spark.sql.catalog.spark_catalog','org.apache.spark.sql.delta.catalog.DeltaCatalog').getOrCreate())
s.sparkContext.setLogLevel('ERROR')
r=redis.Redis(host='127.0.0.1',db=0,decode_responses=True)
run='isolated-demo-08'
model='rec-test'
key=replay_key(run,model)
assert not r.exists(key)
now=datetime.now(timezone.utc)
for lag in (-1,121):
    assert next(demo_snapshots(lambda:([],now-timedelta(seconds=lag)),r,run=run,model=model,clock=lambda:now,rounds=1)) is None
assert not r.exists(key)
print('EVIDENCE',s.version,r.info()['redis_version'],flush=True)
start=datetime(2019,11,1,tzinfo=timezone.utc)
def event(v,uid,pos=10,sec=0,**changes):
    at=(start+timedelta(seconds=sec)).isoformat()
    d=dict(schema_version=v,log_id=uid,log_type='impression',source='web',replay_run_id=run,
           request_id='req-'+uid,raw_session_id='browser',rec_model_version=model,product_id='1004741',
           position=pos,is_fallback=False)
    if v=='1':d.update(event_time_utc=at,replay_time_utc=at,produced_at_utc=at)
    else:d.update(occurred_at=at,replay_clock_at=at,produced_at=at)
    if v=='3':d.update(is_exploration=True)
    return dict(d,**changes)
def frame(*records):
    return s.createDataFrame([(0,i,json.dumps(d)) for i,d in enumerate(records)],'partition int, offset long, value string')
tmp=tempfile.TemporaryDirectory()
path=str(Path(tmp.name)/'bronze_feedback')
old=event('1','old')
ordinary=event('2','ordinary',is_exploration=True)
feedback_rows(frame(old,ordinary)).drop('is_exploration').write.format('delta').save(path)
show=event('3','show',sec=2,event_time_utc='1999-01-01T00:00:00Z')
other=event('3','other',pos=9,product_id='999')
click=event('3','click',sec=3,request_id='req-show',log_type='click',impression_id='show')
write_feedback(frame(old,ordinary,old,other,ordinary,event('2','regular',is_exploration=True)),path)
def stored():
    return {x.log_id:(x.schema_version,x.is_exploration) for x in s.read.format('delta').load(path).select('log_id','schema_version','is_exploration').collect()}
print('EVIDENCE',stored(),flush=True)
assert stored()=={'old':('1',None),'ordinary':('2',None),'regular':('2',None),'other':('3',True)}
ticks=[]
def fetch():
    ticks.append(time.monotonic())
    cutoff=start+timedelta(seconds=1+60*(len(ticks)-1))
    version=DeltaTable.forPath(s,path).history(1).first().version
    rows=delta_rows(s,path,version=version,run=run,model=model,cutoff=cutoff)
    assert len(rows)==(0 if len(ticks)==1 else 3)
    return rows,cutoff
it=demo_snapshots(fetch,r,run=run,model=model,clock=lambda:start+timedelta(seconds=1+60*(len(ticks)-1)),rounds=3)
for i,result in enumerate(it):
    actual=json.loads(r.get(key))
    print('EVIDENCE',json.dumps(dict(round=i+1,start_seconds=round(ticks[-1]-ticks[0],3),result=result,redis=actual)),flush=True)
    assert actual['items']==({'1004741':[1,1]} if i else {}) and actual['slot']==10
    if not i:
        write_feedback(frame(show,click,dict(click,log_id='second-click')),path)
        write_feedback(frame(show,click),path)
assert stored()['show']==stored()['click']==('3',True)
assert s.read.format('delta').load(path).count()==7
assert next(demo_snapshots(lambda:([],start+timedelta(seconds=122)),r,run=run,model=model,clock=lambda:start+timedelta(seconds=122),rounds=1))==0
assert json.loads(r.get(key))==actual
assert not redis.Redis(host='127.0.0.1',db=1).exists(key)
assert all(59.9<=y-x<62 for x,y in zip(ticks,ticks[1:]))
for wrong in [dict(click,is_exploration='true'),dict(show,schema_version='4'),dict(show,is_exploration=False)]:
    try:write_feedback(frame(wrong),path)
    except ValueError:continue
    raise AssertionError('invalid record accepted')
print('EVIDENCE PASS rows=7 DB1_empty=true invalid_rejected=3',flush=True)
s.stop()
tmp.cleanup()
