"""Run only the supplied bounded experiment container and record actual VM identity."""
import base64,json,os,socket,subprocess,sys,time
from pathlib import Path
request=json.loads(base64.urlsafe_b64decode(sys.argv[1]))
run=request['run'];assert run.startswith('vm195s3-') and all(c.isalnum() or c=='-' for c in run)
root=Path('/opt/team5-vm-test/state/cross-vm')/run
root.mkdir(parents=True,exist_ok=True);os.chown(root,20005,20005)
logs=root/'logs';logs.mkdir(exist_ok=True);os.chown(logs,20005,20005)
action=request['action'];result={'host':socket.gethostname(),'action':action,'server_time':time.time()}
if action in ('step','start'):
    label=request['label'];assert all(c.isalnum() or c=='-' for c in label)
    logfile=logs/(label+'.log');started=time.time()
    with logfile.open('wb') as log:
        if action=='step':
            task=subprocess.run(request['command'],stdout=log,stderr=subprocess.STDOUT,timeout=900)
            result.update(returncode=task.returncode,seconds=round(time.time()-started,3))
        else:
            task=subprocess.Popen(request['command'],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            result.update(pid=task.pid,seconds=round(time.time()-started,3))
    result.update(command=request['command'],log=str(logfile))
    if action=='step' and result['returncode']:
        result['log_tail']=logfile.read_text(errors='replace')[-6500:]
elif action=='setup':
    import socket
    port=request['port']
    with socket.socket() as s:s.bind(('127.0.0.1',port))
    image=subprocess.check_output(['docker','image','inspect','team5-test-data06:fa337e4','--format','{{.Id}}'],text=True).strip()
    command=['docker','run','-d','--name',run+'-redis','--label','team5.scope='+run,'--memory','192m',
        '-p',f'127.0.0.1:{port}:6379','redis:8.2','redis-server','--save','','--appendonly','no']
    subprocess.run(command,capture_output=True,check=True,timeout=30)
    result.update(image=image,port=port)
elif action=='cleanup':
    for name in (run+'-writer',run+'-redis'):
        subprocess.run(['docker','stop','-t','5',name],capture_output=True,timeout=20)
        if name.endswith('-redis'):subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=20)
elif action=='finalize':
    from collections import Counter
    verification=json.loads((root/'verification.json').read_text())
    before=json.loads((root/'driver-baseline.json').read_text())
    after=json.loads((root/'driver-restart.json').read_text())
    assert before['host']=='192.168.0.234' and after['host']=='192.168.0.230'
    assert before['query_metadata']==after['query_metadata'] and before['application_id']!=after['application_id']
    assert before['checkpoint']==after['checkpoint'] and before['checkpoint'].startswith('s3a://team5-shop-test/')
    failed=json.loads((root/'capture-failed.json').read_text())
    resumed=json.loads((root/'capture-resumed.json').read_text())
    marker=json.loads((root/'crash-after-ack.json').read_text())
    assert marker['batch']==1 and failed['commits']==[0] and resumed['commits']==[0,1]
    applied=[];progress=[]
    for line in (root/'logs/writer.log').read_text(errors='replace').splitlines():
        if line.startswith('DATA06_REDIS_APPLIED '):applied.extend(json.loads(line.split(' ',1)[1]))
        if line.startswith('DATA07_SPLIT '):progress.append(json.loads(line.split(' ',1)[1]))
    counts=Counter((point[0],point[1]) for point in applied)
    assert len(counts)==10 and all(value==1 for value in counts.values())
    target=resumed['redis_committed_offsets']
    candidates=[p['committed_ms']/1000 for p in progress if all(
        p['end_offsets'].get(run+'-clean',{}).get(part,-1)>=end for part,end in target.items())]
    assert candidates
    caught=min(candidates)
    verification.update(scope='different physical VMs/drivers; Spark checkpoints and RocksDB state in RustFS; Delta tables NFS',
        other_vm_restart_tested=True,rustfs_checkpoint_tested=True,server_poweroff_tested=False,
        driver_before=before,driver_after=after,checkpoint_query_id_equal=True,
        redis_actual_write_ack_count=len(applied),redis_actual_write_ack_duplicate_positions=0,
        crash_at_utc_epoch=marker['at'],redis_caught_up_at_utc_epoch=caught,
        failure_to_redis_caught_up_seconds_unadjusted=round(caught-marker['at'],3))
    clocks=request['clocks'];old=clocks['192.168.0.234']['offset_estimate'];new=clocks['192.168.0.230']['offset_estimate']
    verification['clock_samples']=clocks
    verification['failure_to_redis_caught_up_seconds']=round((caught-new)-(marker['at']-old),3)
    verification['restart_submission_to_caught_up_seconds']=round(caught-new-request['restart_submitted_at'],3)
    verification['recovery_gap_includes_pre_restart_failure_evidence_collection']=True
    verification['storage_probe_before']=json.loads((root/'storage-192.168.0.234.json').read_text())
    verification['storage_probe_after']=json.loads((root/'storage-192.168.0.230.json').read_text())
    (root/'verification.json').write_text(json.dumps(verification,indent=2),encoding='utf-8')
    result['verification']=verification
elif action=='export':
    import hashlib,tarfile
    with (root/'verification.json').open() as f:verification=json.load(f)
    copies=root/'code';copies.mkdir(exist_ok=True)
    release=Path('/opt/team5-vm-test/state/releases')/run/'code'
    hashes={p.relative_to(release).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in release.rglob('*.py')}
    (root/'source-sha256.json').write_text(json.dumps(hashes,indent=2),encoding='utf-8')
    archive=Path('/home/infra-admin/vm-week3-team-stage/cross-vm-evidence.tar.gz')
    with tarfile.open(archive,'w:gz') as stream:stream.add(root,arcname=root.name)
    archive.chmod(0o644)
    result.update(verification=verification,archive={'path':str(archive),'bytes':archive.stat().st_size,
        'sha256':hashlib.sha256(archive.read_bytes()).hexdigest()})
(root/('agent-'+request.get('label',action)+'.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result))
