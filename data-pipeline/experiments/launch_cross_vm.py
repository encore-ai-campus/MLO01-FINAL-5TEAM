from pathlib import Path
import json,os,shutil,tarfile,uuid,zipfile
stage=Path('/home/infra-admin/vm-week3-team-stage');state=Path('/opt/team5-vm-test/state')
run='vm195s3-'+uuid.uuid4().hex[:10];release=state/'releases'/run;release.mkdir()
shutil.copytree(state/'releases/pipeline-ebb78f1afdeb/code',release/'code')
with tarfile.open(stage/'data08-source.tar.gz') as archive:archive.extractall(release/'code',filter='data')
with zipfile.ZipFile(release/'pipeline.zip','w',zipfile.ZIP_DEFLATED,strict_timestamps=False) as archive:
    for path in (release/'code').rglob('*.py'):archive.write(path,path.relative_to(release/'code'))
shutil.copyfile(stage/'cross_vm_agent.py',release/'agent.py')
out=state/'cross-vm'/run;out.mkdir(parents=True)
for path in [release,*release.rglob('*'),out]:os.chown(path,20005,20005)
print(json.dumps({'run_id':run,'release':str(release),'output':str(out)}))
