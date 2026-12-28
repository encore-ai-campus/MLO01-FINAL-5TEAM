"""Own-run host services; no other owner's source or deployment is edited."""
import sys,os,json,time,subprocess,fcntl,importlib.util,signal
from pathlib import Path
from datetime import datetime,timezone,timedelta
RUN='nov-full-20261212'
BASE=Path('/home/control-plane/pipeline-releases/replay-resilience-20261211-286/long-replay')
OUT=BASE/'repair-20261212';ROLE=sys.argv[1]
lock=(OUT/(ROLE+'.lock')).open('w');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def k(*args):
 p=subprocess.run(['kubectl','-n','default',*args],capture_output=True,text=True,timeout=60)
 if p.returncode:raise RuntimeError(p.stderr[-800:])
 return p.stdout
def load(name,path):
 s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
def log(**d):print(json.dumps({'role':ROLE,'at_utc':datetime.now(timezone.utc).isoformat(),**d}),flush=True)
if ROLE=='capture':
 def stop_capture(signum,frame):raise KeyboardInterrupt()
 signal.signal(signal.SIGTERM,stop_capture)
 capture=load('capture',BASE/'tools/long-run-r1/capture_readonly.py')
 capture.DEPLOYMENTS=('spark-decision','redis-consumer','delta-loader')
 # Capturing diagnostic logs is read-only and must continue while Redis is unready.
 # This changes no writer/recovery readiness gate and never writes a ready marker.
 capture.readiness=lambda _: {'ready':True,'mode':'read_only_diagnostics_even_during_recovery'}
 root=Path('/home/control-plane/pipeline-measurements')/RUN/'reboot-resilient';root.mkdir(exist_ok=True)
 cursor=OUT/'capture-cursor.json'
 while True:
  old=json.loads(cursor.read_text()) if cursor.exists() else {}
  since=old.get('since_utc','2026-12-11T19:52:00+00:00')
  folder=root/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
  sys.argv=['capture_readonly.py','--run-id',RUN,'--start','--duration','3600','--interval','30','--output',str(folder),'--since-utc',since]
  try:capture.main()
  except KeyboardInterrupt:
   log(stopped=True,retained_segment=str(folder));raise SystemExit(0)
  status=json.loads((folder/'status.json').read_text())
  stamp=datetime.fromisoformat(status['utc'].replace('Z','+00:00'))-timedelta(seconds=2)
  tmp=cursor.with_suffix('.tmp');tmp.write_text(json.dumps({'since_utc':stamp.isoformat(),'folder':str(folder)}));tmp.replace(cursor)
  load('long_capture',BASE/'tools/long-run-r1/capture_long.py').compress_segment(folder)
elif ROLE=='capacity':
 # The existing disk guard only pauses on low space; it never resumes or deletes.
 code=(BASE/'start-20261211/capacity-watch.py').read_text().replace("'deploy/delta-loader'","'nov-full-repair-helper'").replace("'nov-full-capacity-helper'","'deployment/nov-full-capacity-probe'")
 exec(compile(code,'run-scoped-capacity-watch','exec'),{'__name__':'__main__'})
elif ROLE=='boundary':
 # Persisted per-boundary receipts make restart/retry idempotent.
 while True:
  try:
   # Do not spend the day-close processing timeout waiting for a recovery
   # backlog. The run's original source remains paused until catch-up completes.
   if not (OUT/'catchup-completed.json').exists():time.sleep(15);continue
   ready=json.loads(k('get','deploy','redis-consumer','-o','json')).get('status',{}).get('readyReplicas',0)
   if not ready:time.sleep(15);continue
   marker=json.loads(k('exec','deployment/redis-consumer','--','python3','-c',"import os,json;from redis_connection import connect_redis;c=connect_redis(os.environ['DATA06_REDIS_URL'],db=0,decode_responses=True);m=c.hgetall('rec:redis:recovered');print(json.dumps({'ready':m.get('redis_run_id')==c.info('server')['run_id'] and m.get('replay_run_id')=='nov-full-20261212'}));c.close()"))
   if not marker['ready']:time.sleep(15);continue
   plan=json.loads((BASE/'boundary/launch-plan.json').read_text());offsets=json.loads((BASE/'start-20261211/start-offsets.json').read_text())
   cmd=plan['command_without_start_offsets']+['--start-offsets',json.dumps(offsets['behavior'],sort_keys=True)]
   log(starting=cmd);p=subprocess.Popen(cmd)
   try:p.wait()
   finally:
    if p.poll() is None:p.terminate();p.wait(20)
   raise RuntimeError('Boundary watch exited: '+str(p.returncode))
  except Exception as e:log(error=str(e));time.sleep(15)
else:raise ValueError(ROLE)
