"""Check the Cloud worker contract and gate its rollout on the serving backends."""

import json
import re
import subprocess
import sys
import time

NAME = 'conversion-request-worker'
PROBE = """
import http.client, json, pathlib
token = pathlib.Path('/run/secrets/recommendation_token').read_text().strip()
conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=4)
conn.request('GET', '/internal/model-version/conversion_model',
             headers={'Authorization': 'Bearer ' + token})
response = conn.getresponse()
if response.status != 200:
    raise SystemExit(1)
data = json.load(response)
print(json.dumps([data['conversion_model_version'], data['bundle_sha256']]))
"""


def validate(data):
    doc, template = data['worker'], data['template']
    brokers = data['brokers']
    if len(set(brokers)) != 3:
        raise ValueError('Require all three cloud brokers')
    worker, = doc['spec']['template']['spec']['containers']
    expected, = template['spec']['template']['spec']['containers']
    image = worker['image']
    if not re.fullmatch(r'seonghyeonjo2/final-project:conversion-worker-sha-[0-9a-f]{7,40}@sha256:[0-9a-f]{64}', image):
        raise ValueError('Require a pinned conversion worker release')
    expected['image'] = image
    expected['env'] = [
        dict(name='KAFKA_BOOTSTRAP_SERVERS', value=','.join(brokers)),
        dict(name='CONVERSION_API_URL', value='http://backend/internal/conversion-predictions'),
        dict(name='CONVERSION_WORKER_TOPIC', value='rec_conversion_request'),
        dict(name='CONVERSION_WORKER_FAILED_TOPIC', value='rec_conversion_request_failed'),
        dict(name='CONVERSION_WORKER_GROUP_ID', value='rec_conversion_request'),
    ]
    if doc != template:
        raise ValueError('Check the #430 conversion worker against the cloud inventory and deployment template')


def kube(*args, body=None):
    cmd = ['kubectl', '--kubeconfig=/etc/kubernetes/admin.conf', '-n', 'default', *args]
    return subprocess.run(cmd, input=body, text=True, capture_output=True, check=True, timeout=195).stdout


def replicas():
    deployment = json.loads(kube('get', 'deployment/backend', '-o', 'json'))
    count = deployment['spec']['replicas']
    pods = json.loads(kube('get', 'pods', '-l', 'app=backend', '-o', 'json'))['items']
    names = sorted(p['metadata']['name'] for p in pods if not p['metadata'].get('deletionTimestamp')
                   and any(c['type'] == 'Ready' and c['status'] == 'True'
                           for c in p.get('status', {}).get('conditions', [])))
    return names if count and len(names) == count else []


def check_models():
    names = replicas()
    if not names:
        return False
    models = set()
    for name in names:
        raw = kube('exec', name, '-c', 'fastapi', '--', 'python', '-B', '-c', PROBE)
        version, digest = json.loads(raw)
        if not re.fullmatch(r'conversion-\d{4}\.\d{2}\.\d{2}-\d+', version or ''):
            return False
        if not re.fullmatch('[a-f0-9]{64}', digest or ''):
            return False
        models.add((version, digest))
    return len(models) == 1 and names == replicas()


def wait_for_model():
    kube('rollout', 'status', 'deployment/backend', '--timeout=180s')
    for attempt in range(24):
        try:
            if check_models():
                return
        except (subprocess.SubprocessError, ValueError, TypeError):
            pass
        if attempt < 23:
            time.sleep(5)
    raise ValueError('Backend replicas need the same loaded conversion model and bundle SHA256')


def run(mode, data):
    validate(data)
    if mode == 'contract':
        return 'validated'
    if mode == 'setup' and not kube('get', 'deployment/backend', '--ignore-not-found', '-o', 'name').strip():
        return 'deferred'
    wait_for_model()
    changed = False
    if mode in ('setup', 'all'):
        output = kube('apply', '-f', '-', body=json.dumps(data['worker']))
        changed = output.strip().endswith((' created', ' configured'))
    kube('rollout', 'status', 'deployment/' + NAME, '--timeout=180s')
    actual = json.loads(kube('get', 'deployment/' + NAME, '-o', 'json'))
    desired = data['worker']['spec']['template']['spec']['containers'][0]
    current, = actual['spec']['template']['spec']['containers']
    if (actual['spec']['replicas'] != 1 or actual['status'].get('readyReplicas') != 1
            or current['image'] != desired['image'] or current['env'] != desired['env']):
        raise ValueError('Check conversion worker readiness, image and environment')
    return 'changed' if changed else 'verified'


if __name__ == '__main__':
    print(run(sys.argv[1], json.load(sys.stdin)))
