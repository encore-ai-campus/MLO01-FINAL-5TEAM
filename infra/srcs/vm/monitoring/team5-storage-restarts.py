
import json
import os
import subprocess
import sys
import time
from pathlib import Path

def read(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=8).strip()

unit = sys.argv[1]
log = read('journalctl', '-b', '-u', unit, 'MESSAGE_ID=39f53479d3a045ac8e11786248231fbf',
           '--output=json', '--no-pager', '--quiet')
events = [json.loads(line) for line in log.splitlines()]
count = sum(event.get('UNIT') == unit for event in events)
auto = int(read('systemctl', 'show', unit, '-p', 'NRestarts', '--value'))
labels = 'unit=' + json.dumps(unit)
lines = [
    '# TYPE team5_vm_service_restart_sample_timestamp_seconds gauge',
    f'team5_vm_service_restart_sample_timestamp_seconds{{{labels}}} {int(time.time())}',
    '# TYPE team5_vm_service_restart_journal_available gauge',
    f'team5_vm_service_restart_journal_available{{{labels}}} {int(count > 0)}',
    '# TYPE team5_vm_service_automatic_restarts gauge',
    f'team5_vm_service_automatic_restarts{{{labels}}} {auto}',
]
if count:
    lines += ['# TYPE team5_vm_service_restarts_since_boot gauge',
              f'team5_vm_service_restarts_since_boot{{{labels}}} {count - 1}']
target = Path('/run/team5-storage-restarts/service-restarts.prom')
tmp = target.with_suffix('.pending')
tmp.write_text('\n'.join(lines) + '\n')
os.replace(tmp, target)
