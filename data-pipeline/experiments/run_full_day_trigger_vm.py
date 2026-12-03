"""Sequential, UUID-scoped full-day trigger trial on the team Spark cluster."""
import json,os,socket,subprocess,sys,time,urllib.request
from datetime import datetime,timezone
from pathlib import Path

release=Path(sys.argv[1]);run=release.name
assert release.parent==Path('/opt/team5-vm-test/state/releases') and run.startswith('vm167day-')
state=release.parent.parent;output=state/'data01-day'/run;output.mkdir(parents=True)
image='team5-test-data06:fa337e4';port=16467
report={'run_id':run,'complete':False,'stage':'prepare','cases':{},'case_order':['asap','500ms','1s'],
 'created_at_utc':datetime.now(timezone.utc).isoformat(),'shared_redis_modified':False,
 'other_services_stopped':False,'resource_profile':{'driver_heap':'1536m','executor_heap':'768m',
 'executor_cores':1,'total_executor_cores_per_app':2,'state_partitions':2},
 'redis_mode':'Kafka direct, Kafka group offsets','checkpoint':'RustFS','delta_trigger':'30 seconds',
 'delta_max_offsets':4000,'prediction_sample_permille':100,'feature_definition':'1'}
children=[];logs=[];start=time.monotonic();last_sample=0
def save():
 report['elapsed_seconds']=round(time.monotonic()-start,3)
 temp=output/'progress.tmp';temp.write_text(json.dumps(report,indent=2));temp.replace(output/'progress.json')
def base(name):
 return ['docker','run','--rm','--name',name,'--network','host','--user','20005:20005',
  '--label','team5.scope='+run,'-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
  '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
  '-e','DATA06_CHECKPOINT_ROOT=s3a://team5-shop-test/checkpoints/data08-crossvm/'+run,
  '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro']
def python(name,args):return base(name)+['--entrypoint','python',image,*args]
def spark(name,script,args):
 settings={'spark.driver.host':'192.168.0.230','spark.driver.bindAddress':'192.168.0.230',
 'spark.sql.session.timeZone':'UTC','spark.jars.ivy':'/state/ivy','spark.jars.ivySettings':'/opt/data06/ivy.xml',
 'spark.executor.instances':'2','spark.hadoop.fs.s3a.endpoint':'http://192.168.0.83:9000',
 'spark.hadoop.fs.s3a.endpoint.region':'us-east-1','spark.hadoop.fs.s3a.path.style.access':'true',
 'spark.hadoop.fs.s3a.connection.ssl.enabled':'false',
 'spark.hadoop.hadoop.security.credential.provider.path':'jceks://file/state/.credentials/rustfs-spark.jceks',
 'spark.hadoop.fs.s3a.aws.credentials.provider':'org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider'}
 cmd=base(name)+['--entrypoint','/opt/spark/bin/spark-submit',image,'--master','spark://192.168.0.230:7077',
 '--driver-memory','1536m','--executor-memory','768m','--executor-cores','1','--total-executor-cores','2','--name',name]
 for key,value in settings.items():cmd+=['--conf',key+'='+value]
 return cmd+['--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4',
 '--py-files',str(release/'pipeline.zip').replace(str(state),'/state'),script,*args]
def step(name,command,path,timeout=600):
 with path.open('wb') as log:answer=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,timeout=timeout)
 if answer.returncode:raise RuntimeError(name+' failed; '+str(path))
def launch(name,command,path):
 log=path.open('wb');logs.append(log)
 proc=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
 children.append((name,proc));return proc
def stop():
 for name,proc in children:
  if proc.poll() is None:subprocess.run(['docker','stop','-t','15',name],capture_output=True,timeout=30)
 children.clear()
 for log in logs:log.close()
 logs.clear()
def count(path):
 active={}
 for item in sorted((path/'_delta_log').glob('*.json')):
  for line in item.read_text().splitlines():
   row=json.loads(line)
   if 'remove' in row:active.pop(row['remove']['path'],None)
   if 'add' in row:active[row['add']['path']]=json.loads(row['add']['stats'])['numRecords']
 return sum(active.values())
def ack_count(path):
 return sum(len(json.loads(line.split(' ',1)[1])) for line in path.read_text(errors='replace').splitlines()
            if line.startswith('DATA06_REDIS_APPLIED ')) if path.exists() else 0
def observe(case):
 global last_sample
 values={name:count(case/name) for name in ('bronze_behavior','silver_behavior','feature_history')}
 report['live']={'case':case.name,'rows':values,'redis_acks':ack_count(case/'vm-logs/redis.log')}
 if time.monotonic()-last_sample>20:
  last_sample=time.monotonic()
  snapshot={'at':time.time(),'mem_available_kb':next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:'))}
  try:
   with urllib.request.urlopen('http://192.168.0.230:8080/json/',timeout=5) as response:
    ui=json.load(response);snapshot['spark']={k:ui[k] for k in ('workers','activeapps','coresused','memoryused')}
  except Exception as e:snapshot['error']=type(e).__name__
  with (output/'resources.jsonl').open('a') as stream:stream.write(json.dumps(snapshot)+'\n')
 save();return values
def wait_rows(case,expected,timeout=1800):
 deadline=time.monotonic()+timeout
 while time.monotonic()<deadline:
  if any(p.poll() is not None for _,p in children):raise RuntimeError('Streaming app exited')
  values=observe(case)
  if all(n==expected for n in values.values()) and report['live']['redis_acks']==expected:return
  time.sleep(2)
 raise TimeoutError('Drain exceeded bounded wait')
try:
 save();available=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))*1024
 if available<5*1024**3:raise RuntimeError('Need 5GiB free driver VM memory; existing services unchanged')
 with socket.socket() as sock:sock.bind(('127.0.0.1',port))
 step('prepare',python(run+'-prepare',['/opt/data06/verify_full_day_trigger.py','prepare',run]),output/'prepare.log')
 report['input']=json.loads((release/'input/manifest.json').read_text());save()
 for label,trigger in [('asap','0 seconds'),('500ms','500 milliseconds'),('1s','1 second')]:
  case_run=run+'-case'+label;case=state/'split'/case_run;case.mkdir();logdir=case/'vm-logs';logdir.mkdir()
  for p in (case,logdir):os.chown(p,20005,20005)
  report['stage']='starting-'+label;save()
  redis_name=run+'-redis'
  subprocess.run(['docker','run','-d','--name',redis_name,'--label','team5.scope='+run,
    '--memory','1g','-p',f'127.0.0.1:{port}:6379','redis:8.2','redis-server','--save','','--appendonly','no'],capture_output=True,check=True,timeout=30)
  probe=lambda mode:python(case_run+'-'+mode,['/opt/data06/verify_full_day_trigger.py',mode,case_run])
  step('topics',probe('setup'),logdir/'topics.log')
  ready_args=['/opt/data06/verify_full_day_trigger.py','ready',case_run]
  step('initial-ready',spark(case_run+'-ready',ready_args[0],ready_args[1:]),logdir/'initial-ready.log')
  common=['--run-id',case_run,'--topic',case_run+'-actions','--refined-topic',case_run+'-refined',
   '--kafka','192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092',
   '--continuous','--benchmark-progress','--batch-size','1000']
  commands={'decision':spark(case_run+'-decision','/opt/data06/stream.py',['--stage','decision',*common,
    '--trigger',trigger,'--decision-state-partitions','2','--decision-id-retention-seconds','10800','--replay-speed','10']),
   'delta':spark(case_run+'-delta','/opt/data06/stream.py',['--stage','delta',*common,'--trigger','30 seconds','--delta-batch-size','4000']),
   'redis':python(case_run+'-redis',['-u','/opt/data06/stream.py','--stage','redis',*common,
    '--redis-url',f'redis://127.0.0.1:{port}/0','--redis-direct','--redis-direct-offsets','kafka',
    '--session-safety-ttl-seconds','3600','--prediction-topic',case_run+'-predictions',
    '--prediction-input-calculator','libs.features.redis_purchase_inputs:calculate',
    '--prediction-input-version','purchase-sequence-v1','--replay-prediction-permille','100'])}
  (case/'commands.json').write_text(json.dumps(commands,indent=2))
  for name,command in commands.items():launch(case_run+'-'+name,command,logdir/(name+'.log'))
  report['stage']='warm-'+label;save();step('warm',probe('warm'),logdir/'warm.log');wait_rows(case,20,600)
  report['stage']='replaying-'+label;save()
  publisher=launch(case_run+'-producer',probe('work'),logdir/'producer.log')
  deadline=time.monotonic()+9500
  while publisher.poll() is None:
   if any(p.poll() is not None for name,p in children if p is not publisher):raise RuntimeError('Worker stopped during replay')
   if time.monotonic()>deadline:raise TimeoutError('Producer full-day timeout')
   observe(case);time.sleep(5)
  if publisher.returncode:raise RuntimeError('Day producer failed')
  report['stage']='draining-'+label;save();wait_rows(case,119444)
  stop();report['stage']='verify-'+label;save()
  step('verify',probe('verify'),logdir/'verify.log',900)
  verified=json.loads((case/'verification.json').read_text());verified['trigger']=trigger
  report['cases'][label]=verified;save()
  subprocess.run(['docker','rm','-f',redis_name],capture_output=True,check=True,timeout=30)
 assert len({r['input_sha256'] for r in report['cases'].values()})==1
 report.update(complete=True,stage='complete')
except BaseException as error:
 report.update(stage='failed',error=type(error).__name__+': '+str(error))
finally:
 stop()
 subprocess.run(['docker','rm','-f',run+'-redis'],capture_output=True,timeout=30)
 save()
