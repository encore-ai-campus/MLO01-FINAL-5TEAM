"""Build the VM test overlay from one Git revision; keep exact tested core bytes."""
import argparse,io,json,shutil,subprocess,sys,tarfile
from pathlib import Path

p=argparse.ArgumentParser();p.add_argument('--revision',default='HEAD');p.add_argument('--output',type=Path);args=p.parse_args()
root=Path(__file__).resolve().parents[2];out=args.output or root/'.deps/vm-week3-team';out.mkdir(parents=True,exist_ok=True)
check=subprocess.run([sys.executable,str(Path(__file__).with_name('verify_vm_source_lock.py')),'--revision',args.revision],check=True,capture_output=True,text=True)
docs=root/'data-pipeline/docs/week3-08-rustfs-crossvm-20261203'
lock={r['path']:r for r in json.loads((docs/'runtime-source-lock.json').read_text(encoding='utf-8'))['files']}
names=subprocess.run(['git','ls-tree','-r','--name-only',args.revision],cwd=root,check=True,capture_output=True,text=True).stdout.splitlines()
files={}
for name in names:
 if not name.endswith(('.py','.xml')):continue
 if name.startswith('data-pipeline/data06/'):
  target=name.removeprefix('data-pipeline/data06/')
 elif name.startswith('libs/'):
  target=name
 elif name in ('data-pipeline/reco/__init__.py','data-pipeline/reco/replay_parquet.py','data-pipeline/reco/replay_status.py'):
  target=name.removeprefix('data-pipeline/')
 else:continue
 data=subprocess.run(['git','show',args.revision+':'+name],cwd=root,check=True,capture_output=True).stdout
 if name in lock:
  data=data.replace(b'\r\n',b'\n')
  if lock[name]['runtime_newlines']=='crlf':data=data.replace(b'\n',b'\r\n')
 files[target]=data
with tarfile.open(out/'data08-source.tar.gz','w:gz') as archive:
 for name,data in files.items():
  item=tarfile.TarInfo(name);item.size=len(data);item.mode=0o644;archive.addfile(item,io.BytesIO(data))
for name in ('control_cross_vm.py','cross_vm_agent.py','launch_cross_vm.py'):
 shutil.copyfile(Path(__file__).with_name(name),out/name)
print(json.dumps({'revision':args.revision,'files':len(files),'output':str(out),'credentials_included':False}))
