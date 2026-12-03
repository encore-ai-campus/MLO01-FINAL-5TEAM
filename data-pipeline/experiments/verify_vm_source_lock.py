"""Verify Git source content and reconstruct the exact tested newline bytes."""
import argparse,hashlib,json,subprocess,zipfile
from pathlib import Path

p=argparse.ArgumentParser();p.add_argument('--revision');p.add_argument('--output',type=Path);args=p.parse_args()
root=Path(__file__).resolve().parents[2]
docs=root/'data-pipeline/docs/week3-08-rustfs-crossvm-20261203'
lock=json.loads((docs/'runtime-source-lock.json').read_text(encoding='utf-8'))
result=[]
with zipfile.ZipFile(docs/'vm195s3-tested-core.zip') as archive:
 for item in lock['files']:
  if args.revision:
   source=subprocess.run(['git','show',args.revision+':'+item['path']],cwd=root,capture_output=True,check=True).stdout
  else:source=(root/item['path']).read_bytes()
  lf=source.replace(b'\r\n',b'\n')
  assert hashlib.sha256(lf).hexdigest()==item['git_lf_sha256'],item['path']
  restored=lf.replace(b'\n',b'\r\n') if item['runtime_newlines']=='crlf' else lf
  assert hashlib.sha256(restored).hexdigest()==item['runtime_sha256'],item['path']
  assert restored==archive.read(Path(item['path']).name),item['path']
  compile(restored,item['path'],'exec')
  result.append({'path':item['path'],'git_content_equal':True,'exact_runtime_reconstruction_equal':True,
                 'runtime_sha256':item['runtime_sha256'],'git_lf_sha256':item['git_lf_sha256']})
report={'run_id':lock['run_id'],'revision':args.revision or 'working-tree','verified_files':len(result),'files':result}
if args.output:args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report))
