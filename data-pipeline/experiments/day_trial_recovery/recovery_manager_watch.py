import fcntl,json,os,subprocess,time
from pathlib import Path
from datetime import datetime,timezone
run='vm167day-582ef7cfc0';state=Path('/opt/team5-vm-test/state');folder=state/'data01-day'/run;stage=Path('/home/infra-admin/data01-final-20261203')
lock=(folder/'recovery-watch.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
deadline=time.monotonic()+18*3600;restarts=0
while time.monotonic()<deadline:
    try:
        progress=json.loads((folder/'progress.json').read_text())
        if progress.get('complete') or progress.get('recovery_exhausted'):break
        manager=json.loads((folder/'recovery-manager.json').read_text());pid=manager['manager_pid']
        cmd=Path('/proc')/str(pid)/'cmdline'
        alive=cmd.exists() and str(stage/'recovery_manager.py').encode() in cmd.read_bytes()
        status={'at_utc':datetime.now(timezone.utc).isoformat(),'manager_alive':alive,'manager_pid':pid,'watch_pid':os.getpid(),'manager_restarts':restarts,'stage':progress['stage']}
        (folder/'recovery-watch.json').write_text(json.dumps(status,indent=2))
        if not alive:
            if restarts>=5:
                (folder/'recovery-attention.json').write_text(json.dumps({'reason':'manager restart limit','stage':progress['stage']}));break
            with (stage/'recovery-manager.log').open('ab') as log:
                subprocess.Popen(['python3',str(stage/'recovery_manager.py')],stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True)
            restarts+=1
    except (FileNotFoundError,json.JSONDecodeError):pass
    time.sleep(30)
