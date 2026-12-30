"""02:00 KST gate. Only the controller creates a Pod from the submitted Job."""
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import re
import ssl

ROOT = Path('/var/run/secrets/kubernetes.io/serviceaccount')
NS = 'ci-cd'
TEMPLATE = 'jenkins-cleanup-template'
SEOUL = timezone(timedelta(hours=9))


def api(method, path, payload=None):
    conn = http.client.HTTPSConnection('kubernetes.default.svc', timeout=15,
                                      context=ssl.create_default_context(cafile=str(ROOT / 'ca.crt')))
    headers = {'Authorization': 'Bearer ' + (ROOT / 'token').read_text().strip(),
               'Content-Type': 'application/json'}
    try:
        conn.request(method, path, None if payload is None else json.dumps(payload), headers)
        response = conn.getresponse()
        if response.status == 409 and method == 'POST':
            return None
        if response.status not in (200, 201):
            raise RuntimeError(f'Kubernetes HTTP {response.status}')
        return json.load(response)
    finally:
        conn.close()


def busy(pods):
    if pods['metadata'].get('continue'):
        raise ValueError('Incomplete pod inventory')
    for pod in pods['items']:
        if pod['status'].get('phase') in ('Succeeded', 'Failed') and not pod['metadata'].get('deletionTimestamp'):
            continue
        names = [v.get('persistentVolumeClaim', {}).get('claimName') for v in pod['spec'].get('volumes', [])]
        if 'team5-jenkins-build' in names or pod['metadata']['name'].startswith('team5-ci-'):
            return True
    return False


def protected(root):
    pins = set()
    for phase in ('ci', 'cd'):
        data = json.loads((root / phase / 'success.json').read_bytes())
        if data['schema'] != 1 or data['phase'] != phase or not data['services']:
            raise ValueError('Missing success baseline')
        for row in data['services'].values():
            if not re.fullmatch('sha256:[0-9a-f]{64}', row['digest']) or not row['image'].endswith('@' + row['digest']):
                raise ValueError('Invalid pinned digest')
            pins.add(row['digest'])
        pins.update(re.findall('sha256:[0-9a-f]{64}', json.dumps(data)))
    pending = root / 'cd/pending-cd.json'
    if pending.exists():
        record = json.loads(pending.read_bytes())
        if record['schema'] != 1 or not isinstance(record['candidate']['images'], dict):
            raise ValueError('Invalid pending candidate')
        pins.update(re.findall('sha256:[0-9a-f]{64}', json.dumps(record)))
    return ','.join(sorted(pins))


def launch(now, root=Path('/ledger')):
    if now.hour != 2 or now.minute >= 10:
        return 'skip: outside 02:00-02:09 KST'
    pods = f'/api/v1/namespaces/{NS}/pods'
    batch = f'/apis/batch/v1/namespaces/{NS}'
    if busy(api('GET', pods)):
        return 'skip: CI or cleanup active'
    spec = api('GET', f'{batch}/cronjobs/{TEMPLATE}')['spec']
    if spec['suspend'] is not True:
        raise ValueError('Worker template must stay suspended')
    job = spec['jobTemplate']['spec']
    job['template']['metadata']['annotations'] = {'cleanup.team5/pins': protected(root)}
    name = 'jenkins-build-cleanup-' + now.strftime('%Y%m%d')
    if busy(api('GET', pods)):
        return 'skip: CI started during checks'
    body = dict(apiVersion='batch/v1', kind='Job', metadata=dict(name=name, namespace=NS), spec=job)
    return 'created ' + name if api('POST', batch + '/jobs', body) else 'skip: already scheduled'


if __name__ == '__main__':
    print(launch(datetime.now(SEOUL)))
