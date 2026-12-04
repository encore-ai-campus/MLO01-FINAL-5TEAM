"""Sequential, UUID-scoped full-day trigger trial on the team Spark cluster."""
import json,os,shutil,socket,subprocess,sys,time,urllib.request
from datetime import datetime,timezone
from pathlib import Path

release=Path(sys.argv[1]);run=release.name
assert release.parent==Path('/opt/team5-vm-test/state/releases') and run.startswith('vm167day-')
adopt_requested='--adopt' in sys.argv
recovery_only='--recovery-only' in sys.argv
state=release.parent.parent;output=state/'data01-day'/run;output.mkdir(parents=True,exist_ok=adopt_requested)
tools=release/'tools';tools.mkdir(exist_ok=True)
if not (tools/'verify_full_day_trigger.py').exists():
 shutil.copy2(release/'code/verify_full_day_trigger.py',tools/'verify_full_day_trigger.py')
image='team5-test-data06:fa337e4';port=16467
report={'run_id':run,'complete':False,'stage':'prepare','cases':{},'case_order':['asap','500ms','1s'],
 'created_at_utc':datetime.now(timezone.utc).isoformat(),'shared_redis_modified':False,
 'other_services_stopped':False,'resource_profile':{'driver_heap':'1536m','executor_heap':'768m',
 'executor_cores':1,'total_executor_cores_per_app':2,'state_partitions':2},
 'redis_mode':'Kafka direct, Kafka group offsets','checkpoint':'RustFS','delta_trigger':'30 seconds',
 'delta_storage':'shared NFS test tables','redis_scope':'dedicated loopback 16467; shared Redis unchanged',
 'delta_max_offsets':4000,'prediction_sample_permille':100,'feature_definition':'1'}
metadata_profile={'spark.sql.ui.retainedExecutions':'20','spark.ui.retainedJobs':'20',
 'spark.ui.retainedStages':'50','spark.ui.retainedTasks':'1000',
 'spark.sql.streaming.ui.retainedProgressUpdates':'20','spark.databricks.delta.maxSnapshotLineageLength':'10'}
if adopt_requested:
 report=json.loads((output/'progress.json').read_text())
 report.update(supervisor_revision='durable-producer-resume-v3',processing_source_unchanged=True)
report['driver_metadata_profile']=metadata_profile
children=[];logs=[];adopted=[];commands_by_name={};restart_counts={};start=time.monotonic()-report.get('elapsed_seconds',0);last_sample=0
def save():
 report['elapsed_seconds']=round(time.monotonic()-start,3)
 temp=output/'progress.tmp';temp.write_text(json.dumps(report,indent=2));temp.replace(output/'progress.json')
def base(name):
 return ['docker','run','--rm','--name',name,'--network','host','--user','20005:20005',
  '--label','team5.scope='+run,'-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
  '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
  '-e','DATA06_CHECKPOINT_ROOT=s3a://team5-shop-test/checkpoints/data08-crossvm/'+run,
  '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro',
  '-v',str(release/'tools')+':/opt/benchmark:ro']
def python(name,args):return base(name)+['--entrypoint','python',image,*args]
def spark(name,script,args):
 settings={'spark.driver.host':'192.168.0.230','spark.driver.bindAddress':'192.168.0.230',
 'spark.sql.session.timeZone':'UTC','spark.jars.ivy':'/state/ivy','spark.jars.ivySettings':'/opt/data06/ivy.xml',
 'spark.executor.instances':'2','spark.hadoop.fs.s3a.endpoint':'http://192.168.0.83:9000',
 'spark.hadoop.fs.s3a.endpoint.region':'us-east-1','spark.hadoop.fs.s3a.path.style.access':'true',
 'spark.hadoop.fs.s3a.connection.ssl.enabled':'false',
 'spark.hadoop.hadoop.security.credential.provider.path':'jceks://file/state/.credentials/rustfs-spark.jceks',
 'spark.hadoop.fs.s3a.aws.credentials.provider':'org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider'}
 settings.update(metadata_profile)
 cmd=base(name)+['--entrypoint','/opt/spark/bin/spark-submit',image,'--master','spark://192.168.0.230:7077',
 '--driver-memory','1536m','--executor-memory','768m','--executor-cores','1','--total-executor-cores','2','--name',name]
 for key,value in settings.items():cmd+=['--conf',key+'='+value]
 return cmd+['--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4',
 '--py-files',str(release/'pipeline.zip').replace(str(state),'/state'),script,*args]
def step(name,command,path,timeout=600):
 with path.open('wb') as log:answer=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,timeout=timeout)
 if answer.returncode:raise RuntimeError(name+' failed; '+str(path))
def launch(name,command,path):
 commands_by_name[name]=(command,path)
 log=path.open('ab');logs.append(log)
 proc=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
 children.append((name,proc));return proc
def ensure_workers():
 global adopted
 if adopted:
  running=set(subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines())
  for name in list(adopted):
   if name in running:continue
   command,path=commands_by_name[name]
   adopted.remove(name)
   subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=30)
   launch(name,command,path)
   report.setdefault('automatic_restarts',[]).append({'container':name,'cause':'adopted worker exited; same checkpoint','at_utc':datetime.now(timezone.utc).isoformat()})
   save()
 # A worker restart retains the same checkpoint; do not silently call a fault run normal.
 for index,(name,proc) in enumerate(list(children)):
  if proc.poll() is None or name.endswith('-producer'):continue
  attempts=restart_counts.get(name,0)
  if attempts>=8:raise RuntimeError('Worker restart limit reached: '+name)
  command,path=commands_by_name[name]
  event={'at_utc':datetime.now(timezone.utc).isoformat(),'container':name,'exit_code':proc.returncode,'attempt':attempts+1}
  report.setdefault('automatic_restarts',[]).append(event);save()
  subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=30)
  log=path.open('ab');logs.append(log)
  log.write(('\nDATA01_AUTOMATIC_RESTART '+json.dumps(event)+'\n').encode());log.flush()
  replacement=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
  children[index]=(name,replacement);restart_counts[name]=attempts+1

def stop():
 for name in adopted:subprocess.run(['docker','stop','-t','15',name],capture_output=True,timeout=30)
 adopted.clear()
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
 if adopted:
  running=set(subprocess.check_output(['docker','ps','--filter','label=team5.scope='+run,'--format','{{.Names}}'],text=True).splitlines())
  if not set(adopted)<=running:raise RuntimeError('An adopted streaming worker exited')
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
  ensure_workers()
  values=observe(case)
  committed=0;committed_positions={}
  for line in (case/'vm-logs/redis.log').read_text(errors='replace').splitlines():
   if line.startswith('DATA07_SPLIT '):
    point=json.loads(line.split(' ',1)[1])
    for partition,offset in point['end_offsets'].get(case.name+'-refined',{}).items():
     committed_positions[partition]=max(committed_positions.get(partition,0),offset)
    committed=sum(committed_positions.values())
  if (values['bronze_behavior']==expected and values['silver_behavior']==expected
      and values['feature_history']==report['live']['redis_acks'] and committed>=expected
      and count(case/'raw')==expected and count(case/'refined')==expected):return
  time.sleep(2)
 raise TimeoutError('Drain exceeded bounded wait')
try:
 save();available=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))*1024
 if not adopt_requested:
  if available<5*1024**3:raise RuntimeError('Need 5GiB free driver VM memory; existing services unchanged')
  with socket.socket() as sock:sock.bind(('127.0.0.1',port))
  step('prepare',python(run+'-prepare',['/opt/data06/verify_full_day_trigger.py','prepare',run]),output/'prepare.log')
 report['input']=json.loads((release/'input/manifest.json').read_text());save()
 trials=[('asap','0 seconds')] if recovery_only else [('asap','0 seconds'),('500ms','500 milliseconds'),('1s','1 second')]
 for label,trigger in trials:
  if label in report['cases']:continue
  case_run=run+'-case'+label;case=state/'split'/case_run
  attach=adopt_requested and case.exists() and (case/'commands.json').exists()
  if not attach:case.mkdir()
  logdir=case/'vm-logs';logdir.mkdir(exist_ok=attach)
  for p in (case,logdir):os.chown(p,20005,20005)
  report['stage']='starting-'+label;save()
  redis_name=run+'-redis'
  if not attach:
   subprocess.run(['docker','run','-d','--name',redis_name,'--label','team5.scope='+run,
    '--memory','1g','-p',f'127.0.0.1:{port}:6379','redis:8.2','redis-server','--save','','--appendonly','no'],capture_output=True,check=True,timeout=30)
  probe=lambda mode:python(case_run+'-'+mode,[('/opt/benchmark/reliable_day_producer.py' if mode in ('warm','work') else '/opt/benchmark/verify_full_day_trigger.py' if mode=='verify' else '/opt/data06/verify_full_day_trigger.py'),mode,case_run])
  if not attach:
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
  if not attach:
   (case/'commands.json').write_text(json.dumps(commands,indent=2))
   for name,command in commands.items():launch(case_run+'-'+name,command,logdir/(name+'.log'))
   report['stage']='warm-'+label;save();step('warm',probe('warm'),logdir/'warm.log');wait_rows(case,20,600)
  report['stage']='replaying-'+label;save()
  if attach:
   running=set(subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines())
   for name,command in json.loads((case/'commands.json').read_text()).items():
    full=case_run+'-'+name
    if full in running:
     adopted.append(full);commands_by_name[full]=(command,logdir/(name+'.log'))
    else:
     subprocess.run(['docker','rm','-f',full],capture_output=True,timeout=30)
     launch(full,command,logdir/(name+'.log'))
     report.setdefault('automatic_restarts',[]).append({'container':full,'cause':'supervisor adoption'})
   if not (case/'work-receipts.json').exists() and case_run+'-work' not in running:
    step('producer-reconcile',python(case_run+'-producer-reconcile',['/opt/benchmark/reliable_day_producer.py','recover',case_run]),logdir/'producer-reconcile.log',600)
   deadline=time.monotonic()+9500
   while not (case/'work-receipts.json').exists():
    if time.monotonic()>deadline:raise TimeoutError('Adopted producer full-day timeout')
    ensure_workers();observe(case);time.sleep(5)
  else:
   publisher=launch(case_run+'-producer',probe('work'),logdir/'producer.log')
   deadline=time.monotonic()+9500
   while publisher.poll() is None:
    ensure_workers()
    if time.monotonic()>deadline:raise TimeoutError('Producer full-day timeout')
    ensure_workers();observe(case);time.sleep(5)
   if publisher.returncode:raise RuntimeError('Day producer failed')
  report['stage']='draining-'+label;save();source_receipt=json.loads((case/'work-receipts.json').read_text());wait_rows(case,source_receipt.get('physical_source_events',119444))
  if recovery_only:
   try:
    heap=subprocess.run(['docker','exec',case_run+'-delta','/opt/java/openjdk/bin/jcmd','1','GC.heap_info'],capture_output=True,text=True,timeout=20)
    (case/'delta-recovered-heap.txt').write_text(heap.stdout+heap.stderr)
   except subprocess.TimeoutExpired:pass
  stop();report['stage']='verify-'+label;save()
  step('verify',probe('verify'),logdir/'verify.log',900)
  verified=json.loads((case/'verification.json').read_text());verified['trigger']=trigger
  verified['automatic_restarts']=[e for e in report.get('automatic_restarts',[]) if e['container'].startswith(case_run)]
  verified['normal_comparison_qualified']=not bool(verified['automatic_restarts'])
  if recovery_only:verified.update(qualified_normal_comparison=False,configuration_changed_mid_run=True)
  verified['producer_recovery']=json.loads((case/'work-receipts.json').read_text()).get('recovered',False)
  verified['normal_comparison_qualified']=verified['normal_comparison_qualified'] and not verified['producer_recovery']
  report['cases'][label]=verified;save()
  subprocess.run(['docker','rm','-f',redis_name],capture_output=True,check=True,timeout=30)
 assert len({r['input_sha256'] for r in report['cases'].values()})==1
 if recovery_only:
  report.update(complete=False,stage='failed',recovery_complete=True,
   error='Original Delta driver OOM invalidated normal comparison. All data recovered; results are diagnostic only. Fresh three-condition trial required.')
 else:
  comparison=tools/'compare_trigger_results.py'
  if not comparison.exists():shutil.copy2(release/'code/benchmark_compare.py',comparison)
  subprocess.run([sys.executable,str(comparison),str(state/'split'),run,
    '--output',str(output/'trigger_comparison.json')],check=True,timeout=120)
  report.update(complete=True,stage='complete')
except BaseException as error:
 report.update(stage='failed',error=type(error).__name__+': '+str(error))
finally:
 stop()
 if report.get('complete') or recovery_only:
  subprocess.run(['docker','rm','-f',run+'-redis'],capture_output=True,timeout=30)
 else:report['dedicated_redis_preserved_for_failed_run_audit']=True
 save()
