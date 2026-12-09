"""Run on .228. Defaults to preview; --start creates only the isolated publication Job."""
import argparse,base64,json,subprocess,copy,re
from pathlib import Path

BASE=Path('/home/control-plane/pipeline-releases/data01-publisher-20261209')
ROOT='/state/batch/data01-publisher-20261209'

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt',required=True,type=Path);p.add_argument('--attempt',type=int,default=1);p.add_argument('--start',action='store_true')
    a=p.parse_args();r=json.loads(a.receipt.read_text(encoding='utf8'))
    run=r['run_id'];cutoff=r['boundary_time_utc'];version=r['delta_version']
    if run!='rehearsal-20261210' or type(version) is not int or version<0 or a.attempt<1:raise ValueError('Run/version/attempt outside prepared scope')
    from datetime import datetime
    time=datetime.strptime(cutoff,'%Y-%m-%dT%H:%M:%SZ')
    if time.hour or time.minute or time.second or cutoff<='2019-11-01T00:00:00Z':raise ValueError('Expected a completed daily boundary')
    if not r.get('action_topic') or not r.get('delta_uri'):raise ValueError('Pinned input URI and topic required')
    offsets=r['end_offsets']
    if not offsets or any(type(v) is not int or v<0 for v in offsets.values()):raise ValueError('Invalid boundary offsets')
    for name in ['decision','redis','delta']:
        if any(type(r['completed_offsets'][name].get(k)) is not int or r['completed_offsets'][name][k]<v for k,v in offsets.items()):raise ValueError(name+' has not reached boundary')
    name='data01-publish-'+time.strftime('%Y%m%d')+'-a'+str(a.attempt)
    receipt_path=ROOT+'/receipts/'+time.strftime('%Y%m%d')+'.json'
    j=json.loads((BASE/'publisher-check-r2.job.json').read_text());j['metadata']['name']=name;j['metadata']['labels']['purpose']='daily-fallback-publication'
    c=j['spec']['template']['spec']['containers'][0]
    c['command']=['/bin/sh','-c','export PYTHONPATH='+ROOT+'/vendor:'+ROOT+'/code:${PYTHONPATH}; exec python3 -B '+ROOT+'/batch_runner.py --execute --publish --run-id '+run+' --cutoff '+cutoff+' --delta-version '+str(version)+' --boundary-receipt '+receipt_path]
    # Preparation test deadline is not a full-day job duration estimate.
    j['spec']['activeDeadlineSeconds']=3600
    target=BASE/(name+'.job.json');target.write_text(json.dumps(j,indent=2),encoding='utf8')
    print(json.dumps({'preview_job':str(target),'receipt_target':receipt_path,'creates_job':a.start,'replay_is_not_paused':True}))
    if not a.start:return
    encoded=base64.b64encode(json.dumps(r,sort_keys=True).encode()).decode()
    writer="import pathlib,base64; p=pathlib.Path("+repr(receipt_path)+");b=base64.b64decode("+repr(encoded)+");p.parent.mkdir(parents=True,exist_ok=True);assert not p.exists() or p.read_bytes()==b,'Pinned boundary inputs differ';p.write_bytes(b) if not p.exists() else None"
    subprocess.run(['kubectl','-n','default','exec','deploy/delta-loader','--','python3','-B','-c',writer],check=True,timeout=30)
    subprocess.run(['kubectl','-n','default','create','-f',str(target)],check=True,timeout=30)

if __name__=='__main__':main()
