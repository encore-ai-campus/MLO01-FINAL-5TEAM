"""Forced SSH command on the VM. No shell input, arbitrary services or AWS credentials."""
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

UNIT = 'hybrid-training-tunnel.service'
ROOT = Path('/run/hybrid-control')
SYSTEMCTL = '/usr/bin/systemctl'


def unit(action):
    if action not in ('start', 'stop'):
        raise ValueError('Unknown operation')
    subprocess.run(['/usr/bin/sudo', '-n', SYSTEMCTL, action, UNIT], timeout=20, check=True)


def status():
    output = subprocess.check_output([SYSTEMCTL, 'show', UNIT, '-p', 'ActiveState', '-p', 'InvocationID'],
                                     text=True, timeout=4)
    state = dict(line.split('=', 1) for line in output.splitlines())
    return state['ActiveState'], state['InvocationID']


def probe():
    with socket.create_connection(('127.0.0.1', 15422), timeout=3) as s:
        if not s.recv(255).startswith(b'SSH-2.0-'):
            raise RuntimeError('Training endpoint not ready')


def save(path, lease):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(lease), encoding='utf8')
    tmp.replace(path)


def claim(path, lease, config, owner):
    state, _ = status()
    now = time.monotonic()
    if state not in ('inactive', 'failed'):
        raise RuntimeError('A manual or managed tunnel is already active')
    if lease and lease['owner'] != owner and lease['expires'] > now:
        raise RuntimeError('Reserved for a different run')
    save(path, dict(owner=owner, invocation=None, expires=now + config['max_minutes'] * 60 + 300))


def operate(path, lease, action):
    state, current = status()
    if state not in ('active', 'inactive', 'failed'):
        raise RuntimeError('Tunnel is transitioning')
    active = state == 'active'
    if active and (not current or current != lease['invocation']):
        raise RuntimeError('Do not disturb a manually opened tunnel')
    if action == 'close':
        if active:
            unit('stop')
            if status()[0] not in ('inactive', 'failed'):
                raise RuntimeError('Tunnel did not stop')
        path.unlink()
        return
    if time.monotonic() >= lease['expires']:
        raise RuntimeError('Expired request')
    if not active:
        unit('start')
        state, current = status()
        if state != 'active' or not current:
            raise RuntimeError('SSH service did not start')
        save(path, lease | {'invocation': current})
    probe()


def apply(folder, config, req):
    if set(req) != {'instance_id', 'action', 'owner'} or req['instance_id'] != config['instance_id']:
        raise ValueError('Unexpected request or wrong training target')
    action, owner = req['action'], req['owner']
    if action not in ('claim', 'open', 'close') or not re.fullmatch('[a-f0-9]{64}', owner):
        raise ValueError('Unsupported command or owner')
    path = folder / 'session.json'
    lease = json.loads(path.read_text(encoding='utf8')) if path.exists() else None
    if action == 'claim':
        claim(path, lease, config, owner)
    elif not lease and action == 'close':
        return
    elif not lease or lease['owner'] != owner:
        raise RuntimeError('Run does not own this tunnel')
    else:
        operate(path, lease, action)


def main():
    import fcntl

    if os.environ.get('SSH_ORIGINAL_COMMAND'):
        raise ValueError('Only the fixed control protocol is allowed')
    signal.alarm(40)
    os.umask(0o077)
    config = json.loads(Path('/etc/hybrid-control.json').read_text(encoding='utf8'))
    raw = sys.stdin.buffer.read(513)
    if len(raw) > 512:
        raise ValueError('Control request too long')
    # /run is reset on VM boot. Lock before reading or replacing the session.
    with (ROOT / 'lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apply(ROOT, config, json.loads(raw))
    print('ok')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit('Hybrid tunnel control failed: ' + type(error).__name__)
