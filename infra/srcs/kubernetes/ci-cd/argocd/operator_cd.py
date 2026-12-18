"""Stage immutable Spark images in suspended Applications without activating writers."""
import json
from pathlib import Path
import re
import sys

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'dispatcher'))
import operator_ci as ci

ROOT = HERE.parents[1]
ARGO = ('argocd', 'app')
GROUP = 'sparkoperator.k8s.io'
KIND = 'SparkApplication'
PIN = re.compile(re.escape(ci.REPO) + r':spark-stream-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}')


def plan(candidate):
    rev = candidate['commit']
    receipt = candidate['images']['spark-stream']['image']
    checked = {'commit': rev, 'apps': ci.inputs(ROOT)}
    return ci.release(checked, candidate, rev, receipt.split('@')[1], ROOT)['applications']


def source_for(app, image):
    _, name = ci.APPS[app]
    other = next(n for _, n in ci.APPS.values() if n != name)
    source = yaml.safe_load((HERE / 'apps' / (app + '.yaml')).read_bytes())['spec']['source']
    if (source.get('targetRevision') != 'dev'
            or source.get('repoURL') != 'https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git'
            or source.get('path') != 'infra/srcs/kubernetes/spark-operator/streaming'):
        raise ValueError('untrusted Operator source')
    source.pop('directory')
    # The base is shared. Render exactly one CR per Argo Application.
    remove = {'apiVersion': GROUP + '/v1beta2', 'kind': KIND,
              'metadata': {'name': other, 'namespace': 'default'}, '$patch': 'delete'}
    ops = [{'op': 'test', 'path': '/metadata/name', 'value': name},
           {'op': 'test', 'path': '/spec/suspend', 'value': True},
           {'op': 'replace', 'path': '/spec/image', 'value': image}]
    source['kustomize'] = {'patches': [
        {'patch': yaml.safe_dump(remove)},
        {'target': {'group': GROUP, 'kind': KIND, 'name': name}, 'patch': json.dumps(ops)}]}
    return source


def application(cd, app):
    current = json.loads(cd.remote(*ARGO, 'get', app, '--refresh', '-o', 'json'))
    spec = current['spec']
    expected = yaml.safe_load((HERE / 'apps' / (app + '.yaml')).read_bytes())['spec']
    cd.need(current['metadata']['name'] == app and not current['metadata'].get('deletionTimestamp')
            and spec['destination'] == expected['destination'] and spec['project'] == 'default'
            and not spec.get('sources') and not current.get('operation')
            and spec.get('syncPolicy', {}).get('automated') is None, 'unsafe Operator application')
    return current


def idle(cd, app):
    _, name = ci.APPS[app]
    live = cd.get('sparkapplications.' + GROUP, name)
    state = live.get('status', {})
    cd.need(live['metadata']['name'] == name and live['metadata']['namespace'] == 'default'
            and live['spec']['suspend'] is True and not live['metadata'].get('deletionTimestamp')
            and state.get('applicationState', {}).get('state', '') in ('', 'SUSPENDED', 'COMPLETED')
            and not any(v in ('RUNNING', 'PENDING') for v in state.get('executorState', {}).values()),
            'SparkApplication is not safely suspended')
    for pod in cd.get('pods')['items']:
        meta = pod['metadata']
        if (meta['name'].startswith(name + '-') or meta.get('labels', {}).get('sparkoperator.k8s.io/app-name') == name
                or any(r['uid'] == live['metadata']['uid'] for r in meta.get('ownerReferences', []))):
            cd.need(pod['status']['phase'] in ('Failed', 'Succeeded'), 'Operator pod still active')
    return live


def baseline(cd, app, item):
    obj = application(cd, app)
    live = idle(cd, app)
    previous = live['spec']['image']
    history = obj['status']['history'][-1]
    source = obj['spec']['source']
    default = yaml.safe_load((HERE / 'apps' / (app + '.yaml')).read_bytes())['spec']['source']
    cd.need(PIN.fullmatch(previous) and history['source'] == source
            and re.fullmatch('[0-9a-f]{40}', history['revision'])
            and source in (default, source_for(app, previous)), 'unexpected Operator history')
    image = item['patch'][-1]['value']
    return dict(uid=obj['metadata']['uid'], resource=live['metadata']['uid'], previous=previous,
                source=source, revision=history['revision'], target=source_for(app, image),
                image=image, spec=live['spec'])


def synchronize(cd, app, record, owner, revision, recovering=False):
    cd.admission(owner)
    current = application(cd, app)
    live = idle(cd, app)
    src = current['spec']['source']
    target = record['source' if recovering else 'target']
    image = record['previous' if recovering else 'image']
    rev = record['revision'] if recovering else revision
    name = ci.APPS[app][1]
    cd.need(current['metadata']['uid'] == record['uid'] and live['metadata']['uid'] == record['resource']
            and src in ([record['source'], record['target']] if recovering else [record['source']])
            and current['status']['history'][-1]['revision'] in ([revision, record['revision']] if recovering
                                                               else [record['revision']])
            and live['spec']['image'] in ([record['previous'], record['image']] if recovering else [record['previous']])
            and live['spec'] == dict(record['spec'], image=live['spec']['image']), 'Operator drift')
    if src != target:
        patch = [{'op': 'test', 'path': '/metadata/resourceVersion', 'value': current['metadata']['resourceVersion']},
                 {'op': 'replace', 'path': '/spec/source', 'value': target}]
        cd.remote(*ARGO, 'patch', app, '--type', 'json', '--patch', json.dumps(patch))
    rendered = cd.remote(*ARGO, 'manifests', app, '--revision', rev)
    doc, = [x for x in yaml.safe_load_all(rendered) if x]
    expected = dict(record['spec'], image=image)
    cd.need(doc['kind'] == KIND and doc['apiVersion'] == GROUP + '/v1beta2'
            and doc['metadata']['name'] == name and doc['metadata']['namespace'] == 'default'
            and doc['spec'] == expected, 'unsafe Operator render')
    fresh = application(cd, app)
    cd.need(fresh['spec']['source'] == target and fresh['metadata']['uid'] == record['uid']
            and idle(cd, app)['metadata']['resourceVersion'] == live['metadata']['resourceVersion'],
            'concurrent Operator update')
    cd.admission(owner)
    cd.remote(*ARGO, 'sync', app, '--revision', rev, '--resource', GROUP + ':' + KIND + ':' + name,
              '--timeout', '300')
    cd.remote(*ARGO, 'wait', app, '--operation', '--health', '--timeout', '300')
    after = application(cd, app)
    status = after['status']
    actual = idle(cd, app)
    cd.need(after['spec']['source'] == target and after['metadata']['uid'] == record['uid']
            and status['health']['status'] == 'Healthy'
            and (recovering or status['sync']['status'] == 'Synced')
            and status['operationState']['phase'] == 'Succeeded'
            and status['operationState']['syncResult']['revision'] == rev
            and actual['metadata']['uid'] == record['resource'] and actual['spec'] == expected,
            'Operator verification failed')
    cd.audit(app, 'restored' if recovering else 'verified-suspended', revision=rev, image=image)


def deploy(cd, folder, revision, records):
    for app, record in records.items():
        (folder / (app + '.json')).write_text(json.dumps(record), encoding='utf8')
        with (folder / 'journal').open('a', encoding='ascii') as log:
            print(app, file=log)
        cd.audit(app, 'staging-suspended', previous=record['previous'], image=record['image'])
        synchronize(cd, app, record, folder.name, revision)
