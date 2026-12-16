"""Actual PR149 gate, failed S3 publication retry, and bootstrap-to-clock lifecycle."""
import json, importlib.util
import os
from pathlib import Path
from types import SimpleNamespace as R
from datetime import datetime,timedelta,timezone
from threading import Event
from unittest.mock import patch
import boto3
from redis import Redis
from verify_tools import spark_session
from mlops.quality_publication import publish_audit,load_audit,checked_versions
from bootstrap_redis import bootstrap
from reco.replay_status import RedisReplayStatus,prepare_replay_namespace
from redis_contract import publish_batch_values

access_key = os.getenv('AWS_ACCESS_KEY_ID', '')
secret_key = os.getenv('AWS_SECRET_ACCESS_KEY', '')
if not access_key.strip() or not secret_key.strip():
    raise SystemExit('Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY for the local S3Mock service.')

out=Path('/results');spark=spark_session(out);spark.conf.set('spark.databricks.delta.snapshotPartitions','2');spark.sparkContext.setLogLevel('ERROR')
spec=importlib.util.spec_from_file_location('actual_pr149','/pr149/steps.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
s3 = boto3.client(
    's3',
    endpoint_url='http://data0304-s3:9090',
    aws_access_key_id=access_key,
    aws_secret_access_key=secret_key,
    region_name='us-east-1',
)
c=Redis.from_url('redis://pm141-recovery-redis:6379/0',decode_responses=True)
report={}
try:
 for invalid in ({},{'x':True},{'x':1.0},{'x':-1},{'':0}):
  try:checked_versions(invalid)
  except ValueError:pass
  else:raise AssertionError(invalid)
 versions={'silver_behavior':0,'gold_session_feature':7}
 result=('pass',10,10,0,1.,1000,'')
 kwargs=dict(delta_versions=versions)
 put=s3.put_object
 def failed(*a,**kw):raise TimeoutError('injected S3 publication failure after Delta commit')
 with patch.object(s3,'put_object',side_effect=failed):
  try:publish_audit(spark,'/results/audits',s3,'quality-local','pm141','snap','daily',1,result,**kwargs)
  except TimeoutError:pass
  else:raise AssertionError('failure not injected')
 record=publish_audit(spark,'/results/audits',s3,'quality-local','pm141','snap','daily',1,result,**kwargs)
 request=dict(run_id='pm141',snapshot_id='snap',audit_attempt=1,delta_versions=versions,current_version='rec-old',model='rec_model',mode='normal',cutoff_utc='2019-11-18T00:00:00Z',code_version='a'*40)
 audit=load_audit(s3,'quality-local',request)
 mod.run_inputs(request,audit,mod.load_targets('/team/ml/retraining/targets.json'))
 rejected=0
 for bad in ({'silver_behavior':1,'gold_session_feature':7},{'silver_behavior':0},{'silver_behavior':0,'gold_session_feature':7,'extra':0},{'silver_behavior':True,'gold_session_feature':7},{'silver_behavior':0.0,'gold_session_feature':7}):
  try:load_audit(s3,'quality-local',{**request,'delta_versions':bad})
  except ValueError:rejected+=1
 assert rejected==5
 assert spark.read.format('delta').load('/results/audits/quality/pm141/snap/1').count()==1
 report['quality']=dict(pr149_commit=Path('/pr149/commit.txt').read_text().strip(),delta_versions=audit['delta_versions'],pr149_training_allowed=True,invalid_maps_rejected=5,request_mismatches_rejected=rejected,failed_publication_retried_same_attempt=True,delta_rows=1)
 (out/'quality.json').write_text(json.dumps(report,indent=2));print('QUALITY_OK',flush=True)
 if (out/'bootstrap').exists():
  # Publication-only rerun keeps the existing bootstrap evidence intact.
  raise SystemExit(0)
 start=datetime(2019,11,1,tzinfo=timezone.utc)
 raw=spark.createDataFrame([('2019-Oct.csv.gz:0',start-timedelta(minutes=10),'2019-Oct.csv.gz',0,17,1004741,'view'),('2019-Oct.csv.gz:1',start-timedelta(minutes=5),'2019-Oct.csv.gz',1,17,1004739,'purchase')], 'event_id string,event_time timestamp,source string,event_seq long,user_id long,product_id long,event_type string')
 raw.write.parquet('/results/seed.parquet')
 c.hset('rec:clock:current',mapping={'last_run_id':'old-run'})
 c.set('rec:feat:item:v1:stale','old')
 args=R(bootstrap_input=['/results/seed.parquet'],start=start,run_id='new-run',redis_url='redis://pm141-recovery-redis:6379/0',batch_history=None,session_safety_ttl_seconds=3600,feature_definition_version='1')
 root=out/'bootstrap';root.mkdir()
 bootstrap(spark,args,root)
 keys=list(c.scan_iter('rec:feat:*'));before={k:c.dump(k) for k in keys}
 status=RedisReplayStatus(c,'new-run',{})
 status.publish=lambda **kw:None;status.heartbeat=lambda:None
 status._initialize();status.thread.join()
 assert before=={k:c.dump(k) for k in keys}
 assert c.exists('rec:feat:user:17:purchased') and c.exists('rec:feat:session:2019-Oct.csv.gz:0:events')
 assert not c.exists('rec:feat:item:v1:stale')
 c.hset('rec:feat:item:v1:stale',mapping={'features':'{}'})
 publish_batch_values(c,'new-run',{},'1');assert not c.exists('rec:feat:item:v1:stale')
 report['bootstrap']=dict(initial_feature_keys=len(keys),keys_preserved_after_clock=True,purchases_present=True,open_session_present=True,old_batch_removed=True)
 (out/'verification.json').write_text(json.dumps(report,indent=2));print('FOLLOWUPS_OK '+json.dumps(report),flush=True)
finally:spark.stop()
