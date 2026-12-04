"""Own the resumed trial on the VM, independently of the desktop connection."""
import fcntl,json,os,subprocess,time
from datetime import datetime,timezone
from pathlib import Path
run='vm167day-582ef7cfc0';state=Path('/opt/team5-vm-test/state');release=state/'releases'/run;folder=state/'data01-day'/run;stage=Path('/home/infra-admin/data01-final-20261203')
lock=(folder/'recovery-manager.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
deadline=time.monotonic()+18*3600;attempt=0
def report(values):
    values.update(at_utc=datetime.now(timezone.utc).isoformat(),manager_pid=os.getpid())
    temp=folder/'recovery-manager.tmp';temp.write_text(json.dumps(values,indent=2));temp.replace(folder/'recovery-manager.json')
while time.monotonic()<deadline:
    progress=json.loads((folder/'progress.json').read_text())
    if progress.get('complete'):report({'stage':'complete','attempts':attempt});break
    if attempt>=8:
        progress.update(recovery_exhausted=True,stage='failed',requires_attention='Recovery supervisor retry limit')
        (folder/'progress.json').write_text(json.dumps(progress,indent=2));report({'stage':'attention','attempts':attempt});break
    # Do not race the one-off reconciliation already launched during diagnosis.
    if not (state/'split'/(run+'-case500ms')/'work-receipts.json').exists():
        answer=subprocess.run(['docker','inspect',run+'-case500ms-producer-repair'],capture_output=True,text=True)
        if answer.returncode==0 and json.loads(answer.stdout)[0]['State']['Running']:
            report({'stage':'waiting-for-14-event-repair'});time.sleep(5);continue
    attempt+=1
    report({'stage':'running','attempt':attempt})
    with (release/'orchestrator-durable-recovery.log').open('ab') as log:
        process=subprocess.Popen(['python3',str(release/'runner.py'),str(release),'--adopt'],
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    while process.poll() is None:
        report({'stage':'running','attempt':attempt,'runner_pid':process.pid});time.sleep(15)
    progress=json.loads((folder/'progress.json').read_text())
    if progress.get('complete'):report({'stage':'complete','attempts':attempt});break
    error=progress.get('error','')
    progress.setdefault('recovery_supervisor_failures',[]).append({'at_utc':datetime.now(timezone.utc).isoformat(),'error':error,'attempt':attempt})
    if 'verify failed' in error or 'compare_trigger' in error:
        progress.update(recovery_exhausted=True,requires_attention='Integrity verifier failed; evidence retained')
        (folder/'progress.json').write_text(json.dumps(progress,indent=2));report({'stage':'attention','error':error});break
    progress.update(stage='retrying-after-failure',recovery_manager_enabled=True)
    (folder/'progress.json').write_text(json.dumps(progress,indent=2));report({'stage':'retrying','error':error,'attempt':attempt});time.sleep(15)
else:
    progress=json.loads((folder/'progress.json').read_text());progress.update(stage='failed',recovery_exhausted=True,requires_attention='18-hour recovery deadline')
    (folder/'progress.json').write_text(json.dumps(progress,indent=2));report({'stage':'attention','error':'18-hour deadline'})
