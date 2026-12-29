"""Offline MLflow first-sync checks. Never sync, write receipts or grant recovery permission."""
from copy import deepcopy
import hashlib
import json
import re

import release


def one(items, kind):
    obj, = [i for i in items if i['kind'] == kind and i['metadata']['name'] == 'mlflow']
    meta = obj['metadata']
    if meta.get('namespace', 'default') != 'default' or meta.get('deletionTimestamp'):
        raise ValueError('Expected a stable MLflow resource in default')
    return obj


def ports(obj):
    return [{'protocol': 'TCP', **p} for p in obj.get('ports', [])]


def service_ok(obj):
    spec = obj['spec']
    return (spec.get('type', 'ClusterIP') == 'ClusterIP' and spec.get('clusterIP') != 'None'
            and spec.get('selector') == {'app': 'mlflow'}
            and spec.get('sessionAffinity', 'None') == 'None'
            and spec.get('internalTrafficPolicy', 'Cluster') == 'Cluster'
            and not spec.get('publishNotReadyAddresses') and not spec.get('externalIPs')
            and ports(spec) == [dict(name='http', protocol='TCP', port=5000, targetPort='http')])


def probes(container):
    result = {}
    for key in ('startupProbe', 'readinessProbe', 'livenessProbe'):
        if key not in container:
            continue
        probe = deepcopy(container[key])
        http = probe['httpGet']
        if http.get('path') != '/health' or http.get('port') != 'http':
            raise ValueError('Expected MLflow HTTP health probe')
        http.setdefault('scheme', 'HTTP')
        result[key] = dict(dict(periodSeconds=10, timeoutSeconds=1,
                                successThreshold=1, failureThreshold=3), **probe)
    if not {'startupProbe', 'readinessProbe'} <= result.keys():
        raise ValueError('Missing MLflow health probes')
    return result


def pod_contract(dep):
    spec = dep['spec']
    template = spec['template']
    if (spec.get('replicas', 1) != 1 or spec.get('paused') or spec.get('strategy') != {'type': 'Recreate'}
            or spec.get('selector') != {'matchLabels': {'app': 'mlflow'}}
            or template['metadata']['labels'].get('app') != 'mlflow'):
        raise ValueError('Expected a single Recreate replica')
    pod = template['spec']
    c, = pod['containers']
    if (c['name'] != 'mlflow' or pod.get('automountServiceAccountToken') is not False
            or ports(c) != [dict(name='http', protocol='TCP', containerPort=5000)]
            or not pod.get('imagePullSecrets') or pod.get('initContainers')):
        raise ValueError('Unexpected MLflow pod template')
    return (probes(c), pod['imagePullSecrets'], c.get('imagePullPolicy'), c.get('lifecycle'),
            c.get('securityContext', {}), pod.get('securityContext', {}),
            pod.get('terminationGracePeriodSeconds', 30), pod.get('affinity'), pod.get('tolerations', []))


def issues(live, rendered):
    errors = []
    try:
        if not all(service_ok(one(items, 'Service')) for items in (live, rendered)):
            errors.append('mlflow.service')
    except (KeyError, ValueError, TypeError):
        errors.append('mlflow.service')
    try:
        if pod_contract(one(live, 'Deployment')) != pod_contract(one(rendered, 'Deployment')):
            errors.append('mlflow.pod-contract')
    except (KeyError, ValueError, TypeError):
        errors.append('mlflow.pod-contract')
    return errors


def endpoint(items, pod, uid):
    slice_, = [s for s in items if s['kind'] == 'EndpointSlice'
               and s['metadata'].get('labels', {}).get('kubernetes.io/service-name') == 'mlflow']
    meta = slice_['metadata']
    owner, = [o for o in meta.get('ownerReferences', []) if o.get('controller')]
    if (meta.get('deletionTimestamp') or owner['kind'] != 'Service' or owner['uid'] != uid
            or ports(slice_) != [dict(name='http', protocol='TCP', port=5000)]):
        raise ValueError('Unexpected MLflow EndpointSlice')
    ep, = slice_['endpoints']
    ref, state = ep['targetRef'], ep['conditions']
    if (ref['kind'] != 'Pod' or ref['uid'] != pod['uid'] or ref['name'] != pod['name']
            or ref['namespace'] != 'default' or state.get('ready') is not True
            or state.get('terminating') or state.get('serving', True) is not True):
        raise ValueError('Expected one ready endpoint for the running MLflow pod')


def image(dep):
    container, = dep['spec']['template']['spec']['containers']
    return container['image']


def snapshot(live, rendered, revision, differences, runtime):
    items = live['items']
    dep, service = one(items, 'Deployment'), one(items, 'Service')
    pinned = image(one(rendered, 'Deployment'))
    if (len(rendered) != 2 or not re.fullmatch('[0-9a-f]{40}', revision or '')
            or not re.fullmatch(re.escape(release.images.REPO) + r':mlflow-(?:v1|sha-[a-f0-9]{7})@sha256:[a-f0-9]{64}', pinned)):
        raise ValueError('Review the full main revision and pinned MLflow image')
    if (differences not in ([], ['mlflow.mlflow.image']) or image(dep) not in (pinned, pinned.split('@')[0])
            or runtime['active'] != 1 or runtime['terminating'] or not runtime['runtime_match']):
        raise ValueError('Only the same running MLflow digest can be pinned')
    pod, = release.non_evicted_pods(i for i in items if i['kind'] == 'Pod')
    status, = pod['status']['containerStatuses']
    ids = dict(deployment=dep['metadata']['uid'], service=service['metadata']['uid'],
               pod=pod['metadata']['uid'], container=status['containerID'])
    if not all(ids.values()):
        raise ValueError('Missing MLflow identity')
    endpoint(items, pod['metadata'], ids['service'])
    if any(i['kind'] == 'HorizontalPodAutoscaler' and i['spec']['scaleTargetRef']['name'] == 'mlflow'
           for i in items):
        raise ValueError('Review MLflow autoscaling before handover')
    data = json.dumps(sorted(rendered, key=lambda d: d['kind']), sort_keys=True, separators=(',', ':'))
    return dict(mode='review-only', app='mlflow', revision=revision, image=pinned, **ids,
                manifest_sha256=hashlib.sha256(data.encode()).hexdigest(),
                declaration_match=runtime['declaration_match'])


def proof_for(snapshot, proof):
    if proof.get('snapshot') != snapshot:
        raise ValueError('Stale MLflow evidence')
    flags = ('tracking_idle', 'tasks_idle', 'training_idle', 'store', 'writes_paused',
             'locks_held', 'image_available', 'secret_refs_verified')
    if not all(proof.get(k) is True for k in flags):
        raise ValueError('Incomplete MLflow readiness or recovery checks')
    for key in ('experiment_sha256', 'artifact_sha256'):
        if not re.fullmatch('[a-f0-9]{64}', proof.get(key, '')):
            raise ValueError('Missing MLflow readback evidence')


def activation(current, evidence, app):
    before, after = evidence['before'], evidence['after']
    previous = before['snapshot']
    if not all(previous.get(k) for k in ('pod', 'container')) or type(previous.get('declaration_match')) is not bool:
        raise ValueError('Incomplete pre-sync MLflow identity')
    proof_for(previous, before)
    proof_for(current, after)
    for key in ('revision', 'app', 'mode', 'image', 'deployment', 'service', 'manifest_sha256'):
        if previous[key] != current[key]:
            raise ValueError('MLflow recovery baseline changed')
    replaced = previous['pod'] != current['pod'] and previous['container'] != current['container']
    if not current['declaration_match'] or (not previous['declaration_match'] and not replaced):
        raise ValueError('Verify the pinned MLflow replacement')
    if any(before[k] != after[k] for k in ('experiment_sha256', 'artifact_sha256')):
        raise ValueError('MLflow readback mismatch')
    status = app['status']
    last = (status.get('history') or [{}])[-1]
    operation = status.get('operationState', {})
    if (last.get('revision') != current['revision'] or last.get('source') != app['spec']['source']
            or operation.get('phase') != 'Succeeded'
            or operation.get('syncResult', {}).get('revision') != current['revision']):
        raise ValueError('Missing successful manual MLflow sync at the reviewed main revision')
