"""Preview a publication Job by default. Only --start copies a receipt and creates it."""
import argparse,base64,json,subprocess,re,os,shlex,hashlib
from pathlib import Path,PurePosixPath

BASE=Path(__file__).resolve().parent


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt',required=True,type=Path)
    p.add_argument('--run-id',default=os.getenv('DATA_PUBLICATION_RUN_ID') or os.getenv('RUN_ID'))
    p.add_argument('--release-dir',type=Path,default=Path(os.getenv('DATA_PUBLICATION_RELEASE_DIR',str(BASE))))
    p.add_argument('--work-root',default=os.getenv('DATA_PUBLICATION_WORK_ROOT'))
    p.add_argument('--october-path',default=os.getenv('DATA_PUBLICATION_OCTOBER_PATH'))
    p.add_argument('--template',type=Path,default=os.getenv('DATA_PUBLICATION_JOB_TEMPLATE'))
    p.add_argument('--output-dir',type=Path,default=os.getenv('DATA_PUBLICATION_OUTPUT_DIR'))
    p.add_argument('--attempt',type=int,default=1)
    p.add_argument('--start',action='store_true')
    a=p.parse_args()
    if not a.run_id or not re.fullmatch(r'[a-z0-9-]{1,63}',a.run_id) or a.run_id=='current':p.error('Run ID must be 1-63 lowercase letters, digits or hyphens; current is reserved')
    run=a.run_id
    root=a.work_root or '/state/batch/'+run
    for path in (root,a.october_path):
        if path is not None and (not path.startswith('/') or '..' in PurePosixPath(path).parts or any(x in path for x in ('\n','\r','\x00'))):p.error('Container paths must be absolute POSIX paths without traversal')
    r=json.loads(a.receipt.read_text(encoding='utf8'))
    cutoff=r['boundary_time_utc'];version=r['delta_version']
    if r['run_id']!=run or type(version) is not int or version<0 or not 1<=a.attempt<=9999:raise ValueError('Run/version/attempt outside configured scope')
    from datetime import datetime
    time=datetime.strptime(cutoff,'%Y-%m-%dT%H:%M:%SZ')
    if time.hour or time.minute or time.second or cutoff<='2019-11-01T00:00:00Z':raise ValueError('Expected a completed daily boundary')
    if not r.get('action_topic') or not r.get('delta_uri'):raise ValueError('Pinned input URI and topic required')
    offsets=r['end_offsets']
    if not isinstance(offsets,dict) or not offsets or any(type(v) is not int or v<0 for v in offsets.values()):raise ValueError('Invalid boundary offsets')
    for name in ['decision','redis','delta']:
        if any(type(r['completed_offsets'][name].get(k)) is not int or r['completed_offsets'][name][k]<v for k,v in offsets.items()):raise ValueError(name+' has not reached boundary')
    slug=re.sub('[^a-z0-9-]','-',run.lower())[:16].strip('-') or 'run'
    name='fallback-'+slug+'-'+hashlib.sha256(run.encode()).hexdigest()[:8]+'-'+time.strftime('%Y%m%d')+'-a'+str(a.attempt)
    receipt_path=str(PurePosixPath(root)/'receipts'/run/(time.strftime('%Y%m%d')+'.json'))
    template=a.template or a.release_dir/'publisher-check-r2.job.json'
    j=json.loads(template.read_text(encoding='utf8'))
    j['metadata']={'name':name,'namespace':'default','labels':{'purpose':'daily-fallback-publication'}}
    j.pop('status',None)
    for key in ('selector','manualSelector'):j['spec'].pop(key,None)
    j['spec']['template'].setdefault('metadata',{}).pop('creationTimestamp',None)
    j['spec']['template']['metadata']['labels']={'purpose':'daily-fallback-publication','publication-run-hash':hashlib.sha256(run.encode()).hexdigest()[:8]}
    c=j['spec']['template']['spec']['containers'][0]
    command=['python3','-B',str(PurePosixPath(root)/'batch_runner.py'),'--execute','--publish','--run-id',run,'--work-root',root,'--cutoff',cutoff,'--delta-version',str(version),'--boundary-receipt',receipt_path]
    if a.october_path:command+=['--october-path',a.october_path]
    pythonpath=str(PurePosixPath(root)/'vendor')+':'+str(PurePosixPath(root)/'code')
    c['command']=['/bin/sh','-c','export PYTHONPATH='+shlex.quote(pythonpath)+':"${PYTHONPATH:-}"; exec '+shlex.join(command)]
    c.pop('args',None)
    j['spec']['activeDeadlineSeconds']=3600
    output=a.output_dir or a.release_dir
    output.mkdir(parents=True,exist_ok=True)
    target=output/(name+'.job.json')
    raw=json.dumps(j,indent=2)
    if target.exists() and target.read_text(encoding='utf8')!=raw:raise ValueError('Preview Job inputs changed; use another attempt or output directory')
    target.write_text(raw,encoding='utf8')
    print(json.dumps({'preview_job':str(target),'job_name':name,'run_id':run,'work_root':root,'receipt_target':receipt_path,'fallback_prefix':'fallback/'+run+'/','creates_job':a.start,'replay_is_not_paused':True}))
    if not a.start:return
    encoded=base64.b64encode(json.dumps(r,sort_keys=True).encode()).decode()
    writer="import pathlib,base64; p=pathlib.Path("+repr(receipt_path)+");b=base64.b64decode("+repr(encoded)+");p.parent.mkdir(parents=True,exist_ok=True);assert not p.exists() or p.read_bytes()==b,'Pinned boundary inputs differ';p.write_bytes(b) if not p.exists() else None"
    subprocess.run(['kubectl','-n','default','exec','deploy/delta-loader','--','python3','-B','-c',writer],check=True,timeout=30)
    subprocess.run(['kubectl','-n','default','create','-f',str(target)],check=True,timeout=30)


if __name__=='__main__':main()
