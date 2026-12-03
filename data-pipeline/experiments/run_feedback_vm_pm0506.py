"""Scoped detached team test; never stops other applications or writes Redis."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from datetime import datetime,timezone

release=Path(sys.argv[1]).resolve();run=release.name
state=Path('/opt/team5-vm-test/state');work=state/'feedback'/run
work.mkdir(parents=True,exist_ok=False);os.chown(work,20005,20005)
logs=work/'vm-logs';logs.mkdir();os.chown(logs,20005,20005)
kafka='192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092';topic=run+'-feedback'
image='team5-test-data06:fa337e4';inside='/state/releases/'+run
report={'run_id':run,'card':171,'stage':'preflight','complete':False,'steps':{},
        'created_at_utc':datetime.now(timezone.utc).isoformat(),'topic':topic,
        'scope':'real team Kafka/Spark/Delta with isolated synthetic messages',
        'other_workloads_stopped':False,'redis_modified':False,'resource_profile':{
            'driver_heap':'768m','executor_heap':'768m','executor_cores':1,'total_executor_cores':1},
        'co_running_replay':None}
def save():
    temp=work/'progress.tmp';temp.write_text(json.dumps(report,indent=2),encoding='utf-8');temp.replace(work/'progress.json')
def base(name):
    return ['docker','run','--rm','--name',run+'-'+name,'--network','host','--user','20005:20005',
       '--label','team5.scope='+run,'-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
       '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
       '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro']
def python(name,script,args): return base(name)+['--entrypoint','python',image,'/opt/data06/'+script,*args]
def spark(name,script,args):
    return base(name)+['--entrypoint','/opt/spark/bin/spark-submit',image,'--master','spark://192.168.0.230:7077',
       '--driver-memory','768m','--executor-memory','768m','--executor-cores','1','--total-executor-cores','1',
       '--name',run+'-'+name,'--conf','spark.driver.host=192.168.0.230','--conf','spark.driver.bindAddress=192.168.0.230',
       '--conf','spark.sql.session.timeZone=UTC','--conf','spark.jars.ivy=/state/ivy',
       '--conf','spark.jars.ivySettings=/opt/data06/ivy.xml','--packages',
       'io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0',
       '--py-files',inside+'/pipeline.zip','/opt/data06/'+script,*args]
def step(name,command,expect_failure=False):
    report['stage']=name;save();before=time.monotonic()
    with (logs/(name+'.log')).open('wb') as stream:
        result=subprocess.run(command,stdout=stream,stderr=subprocess.STDOUT,timeout=600)
    report['steps'][name]={'exit_code':result.returncode,'seconds':round(time.monotonic()-before,3)};save()
    text=(logs/(name+'.log')).read_text(encoding='utf-8',errors='replace')
    if expect_failure:
        if result.returncode==0 or 'INJECTED_FEEDBACK_FAILURE_AFTER_DELTA' not in text:
            raise RuntimeError('Expected post-write failure was not observed')
    elif result.returncode: raise RuntimeError('Step failed: '+name)
try:
    save()
    available=int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')))*1024
    report['driver_host_available_bytes']=available;save()
    if available<2*1024**3: raise RuntimeError('Insufficient spare VM memory; replay left untouched')
    step('unit-tests',spark('unit-tests','pm0506_unit.py',[]))
    step('publish-initial',python('publish-initial','feedback_fixture.py',[run,kafka,'initial']))
    args=['--feedback-stage','ingest','--run-id',run,'--topic',topic,'--kafka',kafka]
    step('fail-after-delta',spark('fail-after-delta','feedback_entry.py',[*args,'--fail-after-delta']),True)
    step('read-after-failure',spark('read-after-failure','feedback_inspect.py',[run,'after-failure']))
    step('resume-same-checkpoint',spark('resume-same-checkpoint','feedback_entry.py',args))
    step('publish-retransmit',python('publish-retransmit','feedback_fixture.py',[run,kafka,'retransmit']))
    step('consume-retransmit',spark('consume-retransmit','feedback_entry.py',args))
    step('inspect-final',spark('inspect-final','feedback_inspect.py',[run,'final']))
    measurements=[]
    for path in logs.glob('*.log'):
        for line in path.read_text(encoding='utf-8',errors='replace').splitlines():
            if line.startswith('VM_FEEDBACK_MEASURE '):
                item=json.loads(line.split(' ',1)[1]);item['step']=path.stem;measurements.append(item)
    def percentile(values,q):
        ordered=sorted(values);return ordered[min(len(ordered)-1,int((len(ordered)-1)*q))] if ordered else None
    callback=[];commit=[]
    # Keep per-attempt timing; post-failure retry must not be described as normal latency.
    per_step={}
    for item in measurements:
        read=[item['callback_entry_ms']-p['broker_ms'] for p in item['positions']]
        done=[item['merge_done_ms']-p['broker_ms'] for p in item['positions']]
        per_step[item['step']]={'records':len(read),'append_to_callback_p95_ms':percentile(read,.95),
                              'append_to_merge_done_p95_ms':percentile(done,.95),
                              'timing_includes_cold_start_and_any_recovery_wait':True}
    report['verification']=json.loads((work/'verification-final.json').read_text())
    report['timing_by_attempt']=per_step;report['physical_records_sent']=36;report['unique_logs']=12
    report['same_checkpoint_resume_verified']=True;report['post_write_failure_injected']=True
    report['complete']=True;report['stage']='complete';report['completed_at_utc']=datetime.now(timezone.utc).isoformat()
    (work/'measurements.json').write_text(json.dumps(measurements,indent=2),encoding='utf-8')
except Exception as exc:
    report['stage']='failed';report['error']=type(exc).__name__+': '+str(exc)
    raise
finally: save()

