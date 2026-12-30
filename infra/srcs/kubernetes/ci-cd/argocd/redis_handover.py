"""Offline Redis adoption. Return fingerprints only, never grant a release or write a checkpoint."""
import hashlib
import json
import os
import re
import sys

import job_guard
import redis_transition
import release
import release_lock
import runtime_code as code
from runtime_code import require
from stream_probe import fingerprint


APP, WATCH = code.REDIS, code.WATCHER
INHERITED, EXPLICIT = 'redis-consumer-run', 'nov-full-20261212-run'
CODE_MAPS = {code.MOUNTS[APP].config, code.WATCHER_CONFIG}
KEYS = {'RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED',
        'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON'}
# LF-normalized bytes from 38d0e6979273e4e70fc147ad411fb3e8a193a8e0 (short tag 38d0e69).
# Only redis_kafka.py is replaced by the separately reviewed legacy ConfigMap.
LEGACY_FILES = {
    APP: {'stream.py': '23a6bf3bf7f3c5ceaf07304d92eecaa3fa44d36f848833b0bb2e3ce242b8c423',
          'redis_kafka.py': code.LEGACY_DIGEST,
          'replay_policy.py': '0340befc8975bcac2e8ad66e6d5ad7ff0d4fa8ade38ca0f44f5a04253f3f82fd'},
    WATCH: {'redis_recovery_ready.py': 'fdb9f1a526c4d3d8d927294151ce3ee570730f79fcca4036ac7e3013fe060555'},
}


def expected_files(name, *, promoted=False):
    files = LEGACY_FILES[name]
    if promoted:
        files = {k: code.digest((release.ROOT/'data-pipeline/data06'/k).read_bytes()) for k in files}
    return dict(files, **(code.WATCHER_DIGESTS if name == WATCH else {}))


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def inputs(items):
    """Redact all four public ConfigMaps before they leave the collection process."""
    maps = {d['metadata']['name']: d for d in items}
    require(len(maps) == len(items) and maps.keys() == CODE_MAPS | {INHERITED, EXPLICIT},
            'unexpected Redis input set')
    for obj in items:
        meta = obj['metadata']
        require(obj['kind'] == 'ConfigMap' and meta.get('namespace', 'default') == 'default'
                and meta['uid'] and not meta.get('deletionTimestamp') and not obj.get('binaryData'),
                'invalid Redis input')
    require(all(maps[k].get('immutable') is True for k in CODE_MAPS), 'mutable Redis recovery code')
    source = maps[EXPLICIT]['data']
    require(all(source[k] for k in KEYS) and re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', source['RUN_ID']),
            'incomplete run inputs')
    require(not {'DATA06_REDIS_GROUP_ID', 'PYTHONHOME', 'PYTHONPATH'} & maps[INHERITED]['data'].keys(),
            'unexpected group or import override')
    return dict(uids={k: v['metadata']['uid'] for k, v in maps.items()},
                config=digest({name: maps[name]['data'] for name in (INHERITED, EXPLICIT)}),
                code=code.snapshot(maps[name] for name in CODE_MAPS),
                run=fingerprint(source['RUN_ID']), group=fingerprint(source['RUN_ID'] + '-redis-group'),
                topic=fingerprint(source['REFINED_TOPIC']))


def verify_inputs(summary):
    require(summary.keys() == {'uids', 'code', 'config', 'group', 'topic', 'run'}
            and summary['uids'].keys() == CODE_MAPS | {INHERITED, EXPLICIT}
            and all(summary['uids'].values()), 'missing Redis input identities')
    require(all(re.fullmatch('[a-f0-9]{64}', summary[k]) for k in ('config', 'group', 'topic', 'run')),
            'missing Redis fingerprints')
    hashes = summary['code']
    require(hashes.keys() == CODE_MAPS and hashes[code.MOUNTS[APP].config] == {'redis_kafka.py': code.LEGACY_DIGEST},
            'unexpected legacy Redis code')
    # Offline review compares sources. Preflight additionally requires the independent approval pin.
    spec = code.MOUNTS[WATCH]
    require(hashes[code.WATCHER_CONFIG] == {k: code.source_digest(spec, k) for k in spec.files},
            'unexpected Redis watcher source')


def one(items, kind, name):
    obj, = [i for i in items if i['kind'] == kind and i['metadata']['name'] == name]
    require(not obj['metadata'].get('deletionTimestamp'), 'terminating Redis resource')
    return obj


def mounted(spec):
    system = {v['name'] for v in spec['volumes']
              if v['name'].startswith('kube-api-access-') and 'projected' in v}
    volumes = [dict(v, configMap={k: x for k, x in v['configMap'].items() if (k, x) != ('defaultMode', 420)})
               if 'configMap' in v else v for v in spec['volumes'] if v['name'] not in system]
    return volumes, [(c['name'], c['image'], [m for m in c.get('volumeMounts', []) if m['name'] not in system
                                      or m['mountPath'] != '/var/run/secrets/kubernetes.io/serviceaccount'])
                     for c in spec.get('initContainers', []) + spec['containers']]


def settings(dep, name):
    s = dep['spec']
    selector = {'app': name}
    require(s.get('strategy') == {'type': 'Recreate'} and not s.get('paused')
            and s['selector'] == {'matchLabels': selector}
            and s['template']['metadata']['labels'].get('app') == name, 'unexpected Redis topology')
    if name == WATCH:
        return redis_transition.validate_watcher(dep, code.LEGACY_IMAGE)
    spec, c = redis_transition.validate_consumer(dep)
    require(code.redis_mode(spec) == 'legacy', 'first sync must retain the legacy Redis image and mount')
    bindings = {e['name']: e.get('valueFrom', {}).get('configMapKeyRef') for e in c['env']}
    require(len(bindings) == len(c['env']) and
            all(bindings[k] == {'name': EXPLICIT, 'key': k} for k in KEYS), 'changed Redis run binding')
    init, = spec['initContainers']
    require(init['name'] == 'provide-prometheus-client'
            and init.get('securityContext', {}).get('allowPrivilegeEscalation') is False
            and not init.get('envFrom') and not init.get('env')
            and init['volumeMounts'] == [{'name': 'metrics-library', 'mountPath': '/shared'}],
            'unexpected Redis initializer')
    return spec


def policy(spec):
    c, = spec['containers']
    probe = c.get('readinessProbe', {})
    http = {'scheme': 'HTTP', **probe.get('httpGet', {})}
    if c['name'] == APP:
        require(http == dict(scheme='HTTP', path='/metrics', port=9110), 'invalid Redis readiness')
    defaults = dict(timeoutSeconds=1, periodSeconds=10, successThreshold=1, failureThreshold=3)
    return (mounted(spec), spec['imagePullSecrets'], spec.get('automountServiceAccountToken'),
            spec.get('terminationGracePeriodSeconds', 30), c.get('securityContext', {}),
            c.get('ports', []), c.get('lifecycle'), c.get('livenessProbe'), c.get('startupProbe'),
            {**defaults, **probe, 'httpGet': http} if probe else None)


def running_id(pod, spec):
    require(release.pod_ready(pod) and not pod['metadata'].get('deletionTimestamp')
            and mounted(pod['spec']) == mounted(spec), 'unready or mismatched Redis pod')
    actual = pod['status']
    entry, = actual['containerStatuses']
    init = actual.get('initContainerStatuses', [])
    expected = spec.get('initContainers', []) + spec['containers']
    require(len(init) == len(expected) - 1 and entry.get('ready') is True and entry.get('containerID')
            and all(i['state']['terminated']['exitCode'] == 0 for i in init), 'incomplete Redis startup')
    for c, status in zip(expected, init + [entry]):
        image = re.fullmatch(r'[^@\s]+@(sha256:[0-9a-f]{64})', c['image'])
        require(image and c['name'] == status['name'] and status['imageID'].split('@')[-1] == image[1],
                'Redis image digest differs')
    return entry['containerID']


def parent(obj, kind):
    ref, = [r for r in obj['metadata']['ownerReferences'] if r.get('controller')]
    require(ref['kind'] == kind and ref['uid'], 'wrong Redis controller')
    return ref['uid']


def members(items, dep, pods):
    name, uid = dep['metadata']['name'], dep['metadata']['uid']
    count = 3 if name == APP else 1
    status = dep['status']
    require(uid and status['observedGeneration'] == dep['metadata']['generation']
            and not status.get('terminatingReplicas') and len(pods) == count
            and all(status[k] == count for k in ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas')),
            'unstable Redis fleet')
    owners = {r['metadata']['uid'] for r in items if r['kind'] == 'ReplicaSet'
              and not r['metadata'].get('deletionTimestamp') and parent(r, 'Deployment') == uid}
    require(len({parent(p, 'ReplicaSet') for p in pods}) == 1
            and all(parent(p, 'ReplicaSet') in owners for p in pods), 'foreign or mixed Redis generation')
    result = {p['metadata']['uid']: running_id(p, dep['spec']['template']['spec']) for p in pods}
    require(len(result) == len(set(result.values())) == count and all(result), 'duplicate Redis identity')
    return result


def fleet(items, rendered):
    require(len(rendered) == 2 and all(i['metadata'].get('namespace', 'default') == 'default'
                                       for i in items + rendered), 'unexpected Redis resources')
    require(not any(i['kind'] == 'HorizontalPodAutoscaler' and i['spec']['scaleTargetRef']['name'] in (APP, WATCH)
                    for i in items), 'review Redis autoscaling')
    pvc = one(items, 'PersistentVolumeClaim', 'delta-state')
    require(pvc['status']['phase'] == 'Bound' and pvc['metadata']['uid'], 'Redis recovery PVC is not bound')
    pods = release.non_evicted_pods(i for i in items if i['kind'] == 'Pod')
    require(len(pods) == 4, 'expected three Redis consumers and one watcher')
    result = {}
    for name in (APP, WATCH):
        dep = one(items, 'Deployment', name)
        desired = one(rendered, 'Deployment', name)
        require(policy(settings(dep, name)) == policy(settings(desired, name)), 'Redis runtime policy differs')
        group = [p for p in pods if p['metadata']['labels']['app'] == name]
        result[name] = members(items, dep, group)
    return result


def snapshot(items, rendered, summary, revision):
    require(re.fullmatch('[0-9a-f]{40}', revision or ''), 'expected reviewed GitOps revision')
    verify_inputs(summary)
    return dict(mode='review-only', revision=revision, image=code.LEGACY_IMAGE,
                manifest=digest(sorted(rendered, key=lambda obj: obj['metadata']['name'])),
                deployments={n: one(items, 'Deployment', n)['metadata']['uid'] for n in (APP, WATCH)},
                pvc=one(items, 'PersistentVolumeClaim', 'delta-state')['metadata']['uid'],
                inputs=summary, members=fleet(items, rendered))


def read_files(cd, read, name, spec):
    role = code.MOUNTS[name].container
    pods = cd.get('pods', '-l', 'app=' + name)
    require(not pods.get('metadata', {}).get('continue'), 'incomplete Redis pod list')
    active = release.non_evicted_pods(pods['items'])
    require(len(active) == (3 if name == APP else 1), 'unexpected Redis pod count')
    seen, evidence = set(), []
    for p in active:
        if name == APP:
            require(code.redis_mode(p['spec']) == code.redis_mode(spec), 'Redis runtime mode mismatch')
        seen.add(running_id(p, spec))
        evidence.append(read(cd, name, name, role, 'files', script='stream_probe.py', pod=p['metadata']['name']))
    require(len(seen) == len(active) and all(record == evidence[0] for record in evidence),
            'mixed Redis code or duplicate container')
    return evidence[0]


def running(cd, read, expected=None):
    """Inspect the actual mounted files, including the watcher. Never import its code."""
    consumer = cd.get('deployment', APP)
    spec, c = redis_transition.validate_consumer(consumer)
    mode = code.redis_mode(spec)
    watcher = redis_transition.validate_watcher(cd.get('deployment', WATCH), c['image'])
    inherited = cd.get('configmap', INHERITED)['data']
    require(not {'PYTHONPATH', 'PYTHONHOME', 'DATA06_REDIS_GROUP_ID'} & inherited.keys(),
            'unexpected Redis import or group override')
    if expected is not None:
        require(mode == 'image' and c['image'] == expected, 'wrong Redis release image')
    if mode == 'legacy':
        code.legacy_digest()
    for name, pod in ((APP, spec), (WATCH, watcher)):
        actual = read_files(cd, read, name, pod)
        if mode == 'legacy' or expected is not None:
            require(actual == expected_files(name, promoted=mode == 'image'), 'Redis execution code differs')
        else:
            # An older, already deployed native image need not be the current CI checkout.
            require(actual.keys() == expected_files(name).keys()
                    and all(re.fullmatch('[a-f0-9]{64}', v) for v in actual.values()),
                    'incomplete native Redis file evidence')
            if name == WATCH:
                require(code.WATCHER_DIGESTS.items() <= actual.items(), 'watcher source changed')


def validate_offsets(proof, snapshot):
    members = snapshot['members'][APP]
    owners, offsets = proof['owners'], proof['positions']
    require(proof['group'] == snapshot['inputs']['group'] and proof['topic'] == snapshot['inputs']['topic']
            and owners.keys() == members.keys() and all(isinstance(p, list) and p for p in owners.values()),
            'wrong Redis group or members')
    assigned = [k for parts in owners.values() for k in parts]
    require(type(proof.get('partition_count')) is int and proof['partition_count'] == len(offsets)
            and sorted(assigned) == sorted(offsets) and set(offsets) == {str(i) for i in range(len(offsets))}
            and all(type(n) is int and n >= 0 for n in offsets.values()), 'incomplete Redis partition evidence')


def check_proof(snapshot, proof):
    require(proof['snapshot'] == snapshot, 'stale Redis snapshot')
    flags = ('group_stable', 'caught_up', 'replay_idle', 'recovery_idle', 'tasks_idle', 'training_idle',
             'image_available', 'state_verified', 'admission_verified')
    require(all(proof.get(k) is True for k in flags), 'Redis activity or recovery not verified')
    expected = {uid: expected_files(name) for name, group in snapshot['members'].items() for uid in group}
    require(proof['files'] == expected, 'Redis live file evidence differs')
    validate_offsets(proof, snapshot)


def preflight(snapshot, proof, jobs, lock, resume_guard=None):
    code.legacy_digest()
    require(fingerprint(os.environ.get('CD_STREAM_RUN_ID', '')) == snapshot['inputs']['run'],
            'missing or unreviewed Redis run')
    check_proof(snapshot, proof)
    require(isinstance(proof['owner'], str) and proof['owner'].strip(), 'no release lock owner')
    release_lock.check_owners(lock, release_lock.scopes_for([APP]), proof['owner'])
    require(jobs['kind'] in ('List', 'JobList') and not jobs['metadata'].get('continue')
            and isinstance(jobs['items'], list), 'incomplete Job inventory')
    for job in jobs['items']:
        require(job['kind'] == 'Job' and job['metadata'].get('namespace', 'default') == 'default',
                'unexpected Job inventory')
    blocked = job_guard.blocking(jobs, evidence=resume_guard)
    if any(job['spec'].get('suspend') for job in blocked):
        raise ValueError('protected Job suspended; drain or resume protection unverified')
    require(not blocked, 'protected Job active')


def activation(snapshot, evidence, app):
    before, after = evidence['before'], evidence['after']
    check_proof(snapshot, before)
    check_proof(snapshot, after)
    require(before['application_uid'] == after['application_uid'] == app['metadata']['uid'],
            'Redis Application replaced')
    require(before['positions'] == after['positions'] and before['owner'] == after['owner']
            and all(set(parts) == set(after['owners'][uid]) for uid, parts in before['owners'].items()),
            'Redis offsets, partition owners or lock changed during initial sync')
    status = app['status']
    last = (status.get('history') or [{}])[-1]
    op = status.get('operationState', {})
    require(last.get('revision') == snapshot['revision'] and last.get('source') == app['spec']['source']
            and op.get('phase') == 'Succeeded' and op.get('syncResult', {}).get('revision') == snapshot['revision'],
            'missing successful Redis sync at the reviewed main revision')


if __name__ == '__main__':
    try:
        bundle = json.load(sys.stdin, object_pairs_hook=code.unique)
        require(bundle['kind'] in ('List', 'ConfigMapList') and not bundle['metadata'].get('continue'),
                'incomplete Redis inputs')
        print(json.dumps(inputs(bundle['items']), sort_keys=True))
    except (KeyError, ValueError, IndexError, AttributeError, TypeError):
        sys.exit('Invalid Redis input ConfigMaps')
