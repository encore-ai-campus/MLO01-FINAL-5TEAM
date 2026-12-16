"""UUID-scoped VM benchmark; no shared Redis and no other workloads stopped."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

release=Path(sys.argv[1]);run=release.name
assert release.parent==Path('/opt/team5-vm-test/state/releases') and run.startswith('vm194-')
state=release.parent.parent;out=state/'throughput'/run;out.mkdir(parents=True);os.chown(out,20005,20005)
kafka='192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092';port=16494
image='team5-test-data06:fa337e4';names=[];processes=[]
report={'complete':False,'run_id':run,'stage':'prepare','shared_redis_modified':False,'steps':{}}
def save(): (out/'progress.json').write_text(json.dumps(report,indent=2))
def base(label):
 name=run+'-'+label;names.append(name)
 return ['docker','run','--rm','--name',name,'--network','host','--user','20005:20005','--label','team5.scope='+run,
  '-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
  '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
  '-e','DATA06_CHECKPOINT_ROOT=s3a://team5-shop-test/checkpoints/data08-crossvm/'+run,
  '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro']
def python(label,args):return base(label)+['--entrypoint','python',image,*args]
def spark(label,args):
 settings={'spark.driver.host':'192.168.0.230','spark.driver.bindAddress':'192.168.0.230',
 'spark.sql.session.timeZone':'UTC','spark.jars.ivy':'/state/ivy','spark.jars.ivySettings':'/opt/data06/ivy.xml',
 'spark.hadoop.fs.s3a.endpoint':'http://192.168.0.83:9000','spark.hadoop.fs.s3a.endpoint.region':'us-east-1',
 'spark.hadoop.fs.s3a.path.style.access':'true','spark.hadoop.fs.s3a.connection.ssl.enabled':'false',
 'spark.hadoop.hadoop.security.credential.provider.path':'jceks://file/state/.credentials/rustfs-spark.jceks',
 'spark.hadoop.fs.s3a.aws.credentials.provider':'org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider'}
 cmd=base(label)+['--entrypoint','/opt/spark/bin/spark-submit',image,'--master','spark://192.168.0.230:7077',
 '--driver-memory','1g','--executor-memory','768m','--executor-cores','1','--total-executor-cores','2','--name',run+'-'+label]
 for key,value in settings.items():cmd+=['--conf',key+'='+value]
 return cmd+['--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4',
  '--py-files','/state/releases/'+run+'/pipeline.zip',*args]
def execute(label,cmd,timeout=480):
 report['stage']=label;save();start=time.monotonic()
 with (out/(label+'.log')).open('wb') as log:r=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=timeout)
 report['steps'][label]={'returncode':r.returncode,'seconds':round(time.monotonic()-start,3),'command':cmd};save()
 if r.returncode:raise RuntimeError(label+' failed; inspect its log')
common=['--run-id',run,'--kafka',kafka,'--topic',run+'-behavior','--refined-topic',run+'-clean']
probe=['--run',run,'--kafka',kafka,'--redis-url','redis://127.0.0.1:'+str(port),
 '--output','/state/throughput/'+run,'--workload','/state/releases/'+run+'/workload.parquet']
try:
 save()
 subprocess.run(['docker','run','-d','--name',run+'-redis-store','--label','team5.scope='+run,'--memory','192m',
  '-p','127.0.0.1:'+str(port)+':6379','redis:8.2','redis-server','--save','','--appendonly','no'],capture_output=True,check=True,timeout=30)
 names.append(run+'-redis-store')
 execute('prepare',python('prepare',['/opt/data06/verify_vm_keyed_benchmark.py','prepare',*probe]))
 workers={'decision':spark('decision',['/opt/data06/stream.py','--stage','decision',*common,'--continuous','--benchmark-progress',
   '--trigger','1 second','--decision-state-partitions','2','--replay-speed','10']),
 'redis':python('redis',['-u','/opt/data06/stream.py','--stage','redis',*common,'--continuous','--benchmark-progress',
   '--redis-direct','--redis-direct-offsets','kafka','--session-safety-ttl-seconds','3600','--redis-url','redis://127.0.0.1:'+str(port)])}
 for stage,cmd in workers.items():
  log=(out/(stage+'.log')).open('wb');processes.append((subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT),log))
 for name,speed in [('warm',1000000),('workload',10)]:
  execute('publish-'+name,python('publish-'+name,['-m','reco.replay_parquet','/state/releases/'+run+'/'+name+'.parquet',
    '--speed',str(speed),'--kafka-bootstrap',kafka,'--kafka-topic',run+'-behavior','--kafka-user-key','--kafka-in-flight','256']))
  mode='wait-warm' if name=='warm' else 'wait-final'
  execute(mode,python(mode,['/opt/data06/verify_vm_keyed_benchmark.py',mode,*probe]))
 execute('report',python('report',['/opt/data06/verify_vm_keyed_benchmark.py','report',*probe]))
 # The timed decision comparison excludes Delta contention; catch up Delta afterwards.
 for label in ('decision','redis'):subprocess.run(['docker','stop','-t','10',run+'-'+label],capture_output=True,timeout=25)
 execute('delta',spark('delta',['/opt/data06/stream.py','--stage','delta',*common,'--trigger','30 seconds']),timeout=600)
 report.update(complete=True,stage='complete',throughput=json.loads((out/'throughput.json').read_text()))
except Exception as error:report.update(stage='failed',error=type(error).__name__+': '+str(error))
finally:
 for name in names:subprocess.run(['docker','stop','-t','5',name],capture_output=True,timeout=20)
 for proc,log in processes:
  if proc.poll() is None:proc.terminate()
  log.close()
 save()
 print(json.dumps(report),flush=True)
