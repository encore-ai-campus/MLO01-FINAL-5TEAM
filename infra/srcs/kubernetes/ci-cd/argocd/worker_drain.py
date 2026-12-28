"""Pause one worker generation until its own process confirms completion."""
import json
from pathlib import Path
from time import monotonic, sleep
import uuid

import policy_checks
import release

WORKERS = {'cart-worker': 'cart-worker', 'conversion-request-worker': 'worker'}
WAIT_SECONDS = 60
# Executed only in the selected worker container. Files are local to that container.
CONTROL = """
from pathlib import Path
import re
import sys

mode, token = sys.argv[1:]
root = Path('/tmp/team5-worker-drain')
if not re.fullmatch('[a-f0-9]{32}', token):
    sys.exit('invalid drain token')
request = root / 'request'
ack = root / 'ack'

def read(path):
    try:
        return path.read_text(encoding='ascii')
    except FileNotFoundError:
        return None

current = read(request)
if mode == 'end':
    if current == token:
        request.unlink()
    elif current is not None:
        sys.exit('drain owner changed')
    print('RELEASED')
else:
    if not (root / 'ready').is_file():
        sys.exit('worker does not support draining')
    if mode == 'begin':
        if current is None:
            # Clear any old acknowledgement before publishing a new token atomically.
            ack.unlink(missing_ok=True)
            temp = root / ('request-' + token)
            temp.write_text(token, encoding='ascii')
            temp.replace(request)
        elif current != token:
            sys.exit('another drain request owns this worker')
        print('REQUESTED')
    elif mode == 'status' and current == token:
        print('DRAINED' if read(ack) == token else 'DRAINING')
    else:
        sys.exit('drain request lost')
"""


def check_spec(spec):
    if spec.get('replicas') != 1 or spec.get('strategy', {}).get('type') != 'Recreate' or spec.get('paused'):
        raise RuntimeError('worker must have a single replica and Recreate strategy')


def identity(pod, container):
    status, = [row for row in pod['status']['containerStatuses'] if row['name'] == container]
    return dict(name=pod['metadata']['name'], uid=pod['metadata']['uid'], container=status['containerID'])


def current(cd, app):
    deployment = cd.get('deployment', app)
    check_spec(deployment['spec'])
    pods = release.non_evicted_pods(cd.get('pods', '-l', 'app=' + app)['items'])
    cd.need(len(pods) == 1, 'worker pod count')
    pod, = pods
    cd.need(not pod['metadata'].get('deletionTimestamp'), 'worker pod is terminating')
    cd.need(release.pod_ready(pod), 'worker pod not ready')
    parent, = [ref for ref in pod['metadata']['ownerReferences']
               if ref['kind'] == 'ReplicaSet' and ref.get('controller')]
    replica_set = cd.get('replicaset', parent['name'])
    cd.need(replica_set['metadata']['uid'] == parent['uid'] and
            any(ref['kind'] == 'Deployment' and ref.get('controller')
                and ref['uid'] == deployment['metadata']['uid']
                for ref in replica_set['metadata']['ownerReferences']), 'worker pod owner mismatch')
    result = identity(pod, WORKERS[app])
    cd.need(result['container'], 'worker container is unavailable')
    return result


def command(cd, record, operation):
    return cd.kube('--request-timeout=10s', 'exec', '-i', record['pod']['name'],
                   '-c', WORKERS[record['app']], '--', 'python3', '-B', '-',
                   operation, record['token'], body=CONTROL).strip()


def requested(folder, app, pod):
    return folder / ('drain-' + app + '-' + pod['uid'] + '.json')


def wait(cd, folder, app):
    pod = current(cd, app)
    path = requested(folder, app, pod)
    if path.exists():
        record = json.loads(path.read_bytes())
        cd.need(record['pod'] == pod, 'worker container changed after drain request')
    else:
        record = dict(app=app, pod=pod, token=uuid.uuid4().hex)
        # Record the target before the remote write, whose result could be lost.
        path.write_text(json.dumps(record), encoding='utf8')
    cd.need(command(cd, record, 'begin') == 'REQUESTED', 'worker drain request not confirmed')
    cd.audit(app, 'drain-requested', pod=pod['name'], uid=pod['uid'], token=record['token'])
    deadline = monotonic() + WAIT_SECONDS
    while monotonic() < deadline:
        cd.need(current(cd, app) == pod, 'worker changed during drain')
        result = command(cd, record, 'status')
        if result == 'DRAINED':
            cd.audit(app, 'drained', pod=pod['name'])
            return
        cd.need(result == 'DRAINING', 'invalid worker drain response')
        sleep(0.5)
    raise policy_checks.Deferred('worker drain did not finish: ' + app)


def verify(cd, folder, app):
    pod = current(cd, app)
    record = json.loads(requested(folder, app, pod).read_bytes())
    cd.need(record['pod'] == pod and command(cd, record, 'status') == 'DRAINED',
            'worker is no longer drained')


def cleanup(cd, folder, unsafe_workers):
    failed = set()
    for path in folder.glob('drain-*.json'):
        record = json.loads(path.read_bytes())
        app, before = record['app'], record['pod']
        if app in unsafe_workers:
            continue
        try:
            pods = cd.get('pods', '--field-selector', 'metadata.name=' + before['name'])['items']
            pods = release.non_evicted_pods(pods)
            if not pods or pods[0]['metadata']['uid'] != before['uid']:
                continue
            pod, = pods
            if identity(pod, WORKERS[app]) != before:
                continue
            cd.need(command(cd, record, 'end') == 'RELEASED', 'worker drain release not confirmed')
            cd.audit(app, 'drain-released', pod=before['name'])
        except Exception as exc:
            failed.add(app)
            cd.audit(app, 'drain-release-failed', pod=before['name'], reason=type(exc).__name__)
    return failed
