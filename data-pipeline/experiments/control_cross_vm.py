"""Coordinate different-VM drivers without copying any credential value."""
import base64,getpass,json,shlex,subprocess,time
from pathlib import Path

root=Path(__file__).resolve().parents[2];stage=root/'.deps/vm-week3-team'
options=['-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',
 '-o','UserKnownHostsFile='+str(root/'.deps/team5-vm-known-hosts'),'-i','C:/Users/Playdata/.ssh/wsl-team5-k8s02-deploy']
password=getpass.getpass('VM sudo authentication: ')
host_old='192.168.0.234';host_new='192.168.0.230'
report={'complete':False,'stage':'launch','steps':{},'other_services_stopped':False}
def save():
 (stage/'cross-vm-status.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
def ssh(host,command,timeout=1200):
 reply=subprocess.run(['ssh',*options,'infra-admin@'+host,command],input=password+'\n',capture_output=True,text=True,timeout=timeout)
 if reply.returncode:raise RuntimeError(reply.stdout[-1500:]+reply.stderr.replace(password,'<redacted>')[-1500:])
 return json.loads(reply.stdout)
launch=ssh(host_new,'sudo -S -p VM_SUDO_AUTH python3 /home/infra-admin/vm-week3-team-stage/launch_cross_vm.py')
run=launch['run_id'];release=launch['release'];output='/state/cross-vm/'+run
report.update(run_id=run,release=release,output=output);save();print(json.dumps(launch),flush=True)
image='team5-test-data06:fa337e4';port=16389
kafka='192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092'
checkpoint='s3a://team5-shop-test/checkpoints/data08-crossvm'
def agent(host,action,**kwargs):
 payload=base64.urlsafe_b64encode(json.dumps({'run':run,'action':action,**kwargs}).encode()).decode()
 return ssh(host,'sudo -S -p VM_SUDO_AUTH python3 '+release+'/agent.py '+shlex.quote(payload))
def base(host,label):
 return ['docker','run','--rm','--name',run+'-'+label,'--network','host','--user','20005:20005',
  '--label','team5.scope='+run,'-e','HOME=/tmp','-e','SPARK_LOCAL_IP='+host,
  '-e','VERIFY_DRIVER_HOST='+host,'-e','VERIFY_PHASE='+label,'-e','DATA06_CHECKPOINT_ROOT='+checkpoint,
  '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
  '-v','/opt/team5-vm-test/state:/state','-v',release+'/code:/opt/data06:ro']
common=['--run',run,'--kafka',kafka,'--redis','redis://127.0.0.1:'+str(port)+'/0','--output',output]
def command(host,label,mode,spark=False):
 if not spark:return base(host,label)+['--entrypoint','python',image,'/opt/data06/verify_publish_restart.py',mode,*common]
 settings={
  'spark.driver.host':host,'spark.driver.bindAddress':host,'spark.sql.session.timeZone':'UTC',
  'spark.jars.ivy':'/state/ivy','spark.jars.ivySettings':'/opt/data06/ivy.xml',
  'spark.hadoop.fs.s3a.endpoint':'http://192.168.0.83:9000','spark.hadoop.fs.s3a.endpoint.region':'us-east-1',
  'spark.hadoop.fs.s3a.path.style.access':'true','spark.hadoop.fs.s3a.connection.ssl.enabled':'false',
  'spark.hadoop.hadoop.security.credential.provider.path':'jceks://file/state/.credentials/rustfs-spark.jceks',
  'spark.hadoop.fs.s3a.aws.credentials.provider':'org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider'}
 cmd=base(host,label)+['--entrypoint','/opt/spark/bin/spark-submit',image,'--master','spark://192.168.0.230:7077',
  '--driver-memory','1g','--executor-memory','768m','--executor-cores','1','--total-executor-cores','2',
  '--name',run+'-'+label]
 for key,value in settings.items():cmd+=['--conf',key+'='+value]
 return cmd+['--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4',
  '--py-files','/state/releases/'+run+'/pipeline.zip','/opt/data06/verify_publish_restart.py',mode,*common]
def step(host,label,mode,spark=False,crash=False):
 report['stage']=label;save();print('CROSS_VM '+label+' '+host,flush=True)
 result=agent(host,'step',label=label,command=command(host,label,mode,spark))
 report['steps'][label]=result;save()
 if crash:
  assert result['returncode']==93 and 'HARD_EXIT_AFTER_ACK_BEFORE_COMMIT' in result.get('log_tail','')
 elif result['returncode']:raise RuntimeError(json.dumps(result))
clocks={}
try:
 # Reuse setup to collect clocks; no service on the old VM is changed.
 for host in (host_old,host_new):
  t0=time.time();value=agent(host,'clock');t1=time.time()
  clocks[host]={'offset_estimate':value['server_time']-(t0+t1)/2,'uncertainty_seconds':(t1-t0)/2}
 report['clocks']=clocks;save()
 report['stage']='storage-old';save()
 step(host_old,'storage-old','storage',True)
 step(host_new,'storage-new','storage',True)
 report['redis']=agent(host_new,'setup',port=port);save()
 step(host_new,'prepare','prepare')
 writer=base(host_new,'writer')+['--entrypoint','python',image,'-u','/opt/data06/stream.py','--stage','redis',
  '--run-id',run,'--topic',run+'-behavior','--refined-topic',run+'-clean','--kafka',kafka,
  '--redis-url','redis://127.0.0.1:'+str(port)+'/0','--continuous','--redis-direct',
  '--redis-direct-offsets','kafka','--benchmark-progress','--session-safety-ttl-seconds','3600']
 report['writer']=agent(host_new,'start',label='writer',command=writer);save()
 step(host_old,'baseline','decision',True)
 step(host_new,'suffix','suffix')
 step(host_old,'crash-after-ack','crash',True,True)
 step(host_new,'capture-failed','capture-failed',True)
 restart_submitted=time.time()
 step(host_new,'restart','decision',True)
 step(host_new,'capture-resumed','capture-resumed',True)
 step(host_new,'tail','tail')
 step(host_new,'prove-restored-state','decision',True)
 step(host_new,'delta','delta',True)
 step(host_new,'final','final',True)
 report['verification']=agent(host_new,'finalize',clocks=clocks,restart_submitted_at=restart_submitted)['verification']
 report.update(complete=True,stage='complete');save()
except Exception as error:
 report.update(stage='failed',error=type(error).__name__+': '+str(error));save()
 print(json.dumps({'complete':False,'error':report['error']}),flush=True)
finally:
 report['cleanup']=agent(host_new,'cleanup');save()
 if report['complete']:
  report['export']=agent(host_new,'export');save();print(json.dumps(report['verification']),flush=True)
