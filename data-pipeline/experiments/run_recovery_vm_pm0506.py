"""Run an isolated Redis recovery test on the actual team Spark/Kafka cluster."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

release=Path(sys.argv[1]).resolve();run=release.name
assert release.parent==Path('/opt/team5-vm-test/state/releases') and run.startswith('vm172-')
state=release.parent.parent;root=state/'recovery'/run;root.mkdir(parents=True,exist_ok=False);os.chown(root,20005,20005)
container=run+'-redis';port=16386
report={'run_id':run,'card':172,'complete':False,'stage':'preflight','created_at_utc':datetime.now(timezone.utc).isoformat(),
    'shared_redis_modified':False,'other_workloads_stopped':False,'redis_container':container,
    'redis_bound_address':'127.0.0.1:'+str(port),'resource_profile':{'driver_heap':'1536m','executor_heap':'1g','total_executor_cores':2}}
started=time.monotonic()
def save():
    report['elapsed_seconds']=round(time.monotonic()-started,3)
    (root/'controller-progress.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
try:
    save()
    memory=int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')))*1024
    if memory<3*1024**3:raise RuntimeError('Insufficient spare VM memory; no shared workload stopped')
    with socket.socket() as sock:sock.bind(('127.0.0.1',port))
    report['stage']='pulling_dedicated_redis_image';save()
    with (root/'redis-image.log').open('wb') as log:
        subprocess.run(['docker','pull','redis:8.2'],stdout=log,stderr=subprocess.STDOUT,timeout=180,check=True)
    report['redis_image']=json.loads(subprocess.check_output(['docker','image','inspect','redis:8.2'],text=True))[0]['RepoDigests']
    subprocess.run(['docker','run','-d','--name',container,'--label','team5.scope='+run,
        '--memory','192m','--cpus','0.5','-p',f'127.0.0.1:{port}:6379','redis:8.2',
        'redis-server','--save','','--appendonly','no'],capture_output=True,check=True,timeout=30)
    deadline=time.monotonic()+30
    while time.monotonic()<deadline:
        if subprocess.run(['docker','exec',container,'redis-cli','ping'],capture_output=True,text=True).stdout.strip()=='PONG':break
        time.sleep(.3)
    else:raise TimeoutError('Dedicated Redis did not become ready')
    report['stage']='spark_bootstrap_recovery_resume';save()
    command=['docker','run','--rm','--name',run,'--network','host','--user','20005:20005',
        '-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
        '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
        '-e','VERIFY_RUN_ID='+run,'-e','VERIFY_OUTPUT=/state/recovery/'+run,
        '-e','VERIFY_REDIS=redis://127.0.0.1:'+str(port)+'/0',
        '-e','VERIFY_KAFKA=192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092',
        '-e','VERIFY_KAFKA_REPLICATION_FACTOR=3','-e','VERIFY_KAFKA_MIN_ISR=2',
        '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro',
        '--entrypoint','/opt/spark/bin/spark-submit','team5-test-data06:fa337e4',
        '--master','spark://192.168.0.230:7077','--driver-memory','1536m','--executor-memory','1g',
        '--executor-cores','1','--total-executor-cores','2','--name',run,
        '--conf','spark.driver.host=192.168.0.230','--conf','spark.driver.bindAddress=192.168.0.230',
        '--conf','spark.sql.session.timeZone=UTC','--conf','spark.jars.ivy=/state/ivy',
        '--conf','spark.jars.ivySettings=/opt/data06/ivy.xml',
        '--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0',
        '--py-files','/state/releases/'+run+'/pipeline.zip','/opt/data06/verify_data06_recovery_contract.py']
    (root/'launch.json').write_text(json.dumps({'command':command,'manifest':json.loads((release/'manifest.json').read_text())},indent=2),encoding='utf-8')
    with (root/'run.log').open('wb') as log:
        result=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,timeout=1500)
    if result.returncode:raise RuntimeError('VM recovery test failed; inspect run.log')
    report['verification']=json.loads((root/'verification.json').read_text())
    assert report['verification']['complete']
    report.update(stage='complete',complete=True)
except Exception as exc:
    report.update(stage='failed',error=type(exc).__name__+': '+str(exc))
finally:
    # Only this controller's UUID-scoped disposable services are stopped.
    subprocess.run(['docker','stop','-t','10',run],capture_output=True,timeout=25)
    subprocess.run(['docker','logs',container],stdout=(root/'redis-server.log').open('wb'),stderr=subprocess.STDOUT)
    subprocess.run(['docker','rm','-f',container],capture_output=True,timeout=30)
    report['disposable_redis_removed']=True
    save()
