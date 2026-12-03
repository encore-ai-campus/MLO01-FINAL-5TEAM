import hashlib,json,os,shutil,subprocess,tarfile,time,uuid,zipfile
from pathlib import Path
state=Path('/opt/team5-vm-test/state');stage=Path('/home/infra-admin/vm-week3-team-stage')
run='vmsolo168-'+uuid.uuid4().hex[:10];release=state/'releases'/run;release.mkdir()
shutil.copytree(state/'releases/pipeline-ebb78f1afdeb/code',release/'code')
with tarfile.open(stage/'solo02-source.tar.gz') as archive:archive.extractall(release/'code',filter='data')
with zipfile.ZipFile(release/'pipeline.zip','w',zipfile.ZIP_DEFLATED,strict_timestamps=False) as archive:
    for p in (release/'code').rglob('*.py'):archive.write(p,p.relative_to(release/'code'))
root=state/'solo168'/run;root.mkdir(parents=True)
for p in [release,root,*release.rglob('*')]:os.chown(p,20005,20005)
cmd=['docker','run','--rm','--name',run,'--network','host','--user','20005:20005','--label','team5.scope='+run,
    '-e','HOME=/tmp','-e','SPARK_LOCAL_IP=192.168.0.230',
    '-e','PYTHONPATH=/opt/data06:/opt/data06-python:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip',
    '-v',str(state)+':/state','-v',str(release/'code')+':/opt/data06:ro','--entrypoint','/opt/spark/bin/spark-submit',
    'team5-test-data06:fa337e4','--master','spark://192.168.0.230:7077','--driver-memory','1536m','--executor-memory','1g',
    '--executor-cores','1','--total-executor-cores','2','--name',run,
    '--conf','spark.driver.host=192.168.0.230','--conf','spark.driver.bindAddress=192.168.0.230',
    '--conf','spark.sql.session.timeZone=UTC','--conf','spark.jars.ivy=/state/ivy','--conf','spark.jars.ivySettings=/opt/data06/ivy.xml',
    '--packages','io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0',
    '--py-files','/state/releases/'+run+'/pipeline.zip','/opt/data06/solo02_check.py',run]
(root/'launch.json').write_text(json.dumps({'run':run,'command':cmd},indent=2),encoding='utf-8')
with (root/'run.log').open('wb') as log:
    task=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=600)
result={'run_id':run,'returncode':task.returncode}
if (root/'progress.json').exists():result['verification']=json.loads((root/'progress.json').read_text())
if task.returncode:result['log_tail']=(root/'run.log').read_text(errors='replace')[-5000:]
else:
    names=('completion_guard.py','session_outcomes.py','reco/visit_outcomes.py','tests/test_done_02510.py')
    (root/'source-sha256.json').write_text(json.dumps({name:hashlib.sha256((release/'code'/name).read_bytes()).hexdigest()
        for name in names},indent=2),encoding='utf-8')
    output=stage/'solo02-evidence.tar.gz'
    with tarfile.open(output,'w:gz') as archive:archive.add(root,arcname=root.name)
    output.chmod(0o644)
    result['archive']={'path':str(output),'bytes':output.stat().st_size,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}
print(json.dumps(result))
