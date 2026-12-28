"""Fail closed on active runs, changed Kubernetes inputs or lost streaming state."""
import json
import os
from pathlib import Path
import sys

import yaml

from stream_probe import fingerprint


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def active(jobs, scope=None):
    if scope not in (None, 'pipeline', 'redis'):
        raise ValueError('unexpected job scope')
    for job in jobs:
        meta = job['metadata']
        template = job['spec']['template']
        names = (meta['name'], meta.get('generateName', ''), meta.get('labels', {}).get('app', ''),
                 template.get('metadata', {}).get('labels', {}).get('app', ''))
        pipeline = scope != 'redis' and (
            any(n.startswith(('event-replay', 'replay', 'day-close')) for n in names)
            or any('replay' in arg for c in template['spec']['containers']
                   for arg in c.get('command', []) + c.get('args', [])))
        redis = scope != 'pipeline' and any(n.startswith(('redis-db0', 'redis-recovery')) for n in names)
        if (pipeline or redis) and not any(c['type'] in ('Complete', 'Failed') and c['status'] == 'True'
                                          for c in job.get('status', {}).get('conditions', [])):
            return True
    return False


def resolved(container, maps):
    values = {}
    for item in container.get('env', []):
        key = item['name']
        require(key not in values, 'duplicate environment key')
        ref = item.get('valueFrom', {}).get('configMapKeyRef')
        if ref:
            data = maps[ref['name']]['data']
            if ref['key'] not in data and ref.get('optional'):
                values[key] = None
            else:
                values[key] = data[ref['key']]
        elif 'value' in item and key not in ('SPARK_IMAGE', 'DELTA_IMAGE'):
            values[key] = item['value']
    return values


def writers(app):
    # The old dev deployment is a single consumer. Only the GitOps fleet is partitioned.
    return 3 if app == 'redis-consumer' and os.getenv('CD_GITOPS_ENABLED') == 'true' else 1


def stable(app, live):
    count = writers(app)
    spec, status = live['spec'], live['status']
    return (spec['strategy']['type'] == 'Recreate' and spec['replicas'] == count
            and not spec.get('paused') and not status.get('terminatingReplicas')
            and status['observedGeneration'] == live['metadata']['generation']
            and all(status[k] == count for k in ('replicas', 'readyReplicas', 'updatedReplicas', 'availableReplicas')))


def signature(pod, app=None):
    containers = pod['containers']
    require(len(containers) == 1, 'unexpected stream containers')
    c = containers[0]
    init = pod.get('initContainers', [])
    sources = c.get('envFrom', [])
    if writers(app) == 3:
        require(not any(e['name'] == 'DATA06_REDIS_GROUP_ID' for e in c.get('env', [])),
                'unexpected Redis group override')
        require(c['name'] == 'redis-consumer' and sources in ([], [{'configMapRef': {'name': 'redis-consumer-run'}}]),
                'unexpected Redis environment source')
        if init:
            require(len(init) == 1 and init[0]['name'] == 'provide-prometheus-client'
                    and init[0].get('volumeMounts') == [{'name': 'metrics-library', 'mountPath': '/shared'}]
                    and not init[0].get('envFrom') and not init[0].get('env'), 'unexpected Redis init')
    else:
        require(not sources and not init, 'unexpected envFrom or init')
    helpers = [(v['image'], v.get('command'), v.get('args')) for v in init]
    env = {v['name']: v.get('valueFrom', v.get('value')) for v in c.get('env', [])
           if v['name'] not in ('SPARK_IMAGE', 'DELTA_IMAGE')}
    # The API server adds v1 and may omit optional=false in live EnvVarSource fields.
    for key, source in env.items():
        if isinstance(source, dict):
            env[key] = {kind: {k: v for k, v in data.items()
                              if (k, v) not in [('apiVersion', 'v1'), ('optional', False)]}
                        for kind, data in source.items()}
    volumes = {v['name']: (v.get('persistentVolumeClaim'), v.get('configMap', {}).get('name'),
                           v.get('secret', {}).get('secretName'), 'emptyDir' in v)
               for v in pod.get('volumes', [])}
    return (c['name'], c.get('command'), c.get('args'), env, c.get('volumeMounts'), volumes, helpers, sources)


def check(app, desired, live, maps, jobs, probe, expected_run, image, phase, before=None):
    require(not active(jobs), 'replay, day close or recovery is active')
    require(probe['run'] == expected_run and expected_run, 'wrong run ID')
    positions = probe['positions']
    require(positions and probe['identity'] and all(type(v) is int and v >= 0 for v in positions.values()),
            'missing or invalid progress')
    if before is not None:
        require(before['identity'] == probe['identity'] and before['env'] == probe['env']
                and before['run'] == expected_run and before['positions'].keys() == positions.keys()
                and all(v >= before['positions'][k] for k, v in positions.items()), 'stream changed or regressed')
    count = writers(app)
    spec = desired['spec']
    require(spec['strategy']['type'] == 'Recreate' and spec['replicas'] == count
            and not spec.get('paused'), 'unexpected Recreate topology')
    require(stable(app, live), 'writer not stable')
    if count == 3:
        require(probe.get('group_verified') is True and (before is None or before.get('group_verified') is True),
                'missing Redis group evidence')
    pod = desired['spec']['template']['spec']
    actual = live['spec']['template']['spec']
    require(signature(pod, app) == signature(actual, app), 'stream settings differ from the live Deployment')
    c = pod['containers'][0]
    if app in ('spark', 'spark-nov-full', 'delta'):
        variable = 'DELTA_IMAGE' if app == 'delta' else 'SPARK_IMAGE'
        require([e.get('value') for e in c['env'] if e['name'] == variable] == [c['image']]
                and f'spark.kubernetes.container.image=$({variable})' in c['args'], 'executor binding differs')
    if phase != 'before':
        require(c['image'] == image, 'unexpected rendered image')
        for entry in c.get('env', []):
            if entry['name'] in ('SPARK_IMAGE', 'DELTA_IMAGE'):
                require(entry.get('value') == image, 'executor image mismatch')
    if phase == 'after':
        current = actual['containers'][0]
        require(current['image'] == image, 'unexpected live image')
        for entry in current.get('env', []):
            if entry['name'] in ('SPARK_IMAGE', 'DELTA_IMAGE'):
                require(entry.get('value') == image, 'live executor image mismatch')
    values = resolved(c, maps)
    if count == 3 and c.get('envFrom'):
        inherited = maps['redis-consumer-run']['data']
        require('DATA06_REDIS_GROUP_ID' not in inherited, 'unexpected Redis group override')
        # Explicit env entries take priority over envFrom in the GitOps Deployment.
        for key in inherited.keys() & probe['env'].keys():
            values.setdefault(key, inherited[key])
    for key, value in values.items():
        require(probe['env'].get(key) == (None if value is None else fingerprint(value)),
                'running pod and configuration disagree: ' + key)
    tokens = c.get('command', []) + c.get('args', [])

    def flag(key):
        require(tokens.count(key) == 1, 'missing or repeated ' + key)
        return tokens[tokens.index(key) + 1]

    if app == 'feedback-bronze-1216':
        require(flag('--run-id') == expected_run == app and flag('--topic') == 'rec_feedback',
                'unexpected feedback stream')
    else:
        require(values['RUN_ID'] == expected_run and flag('--run-id') == '$(RUN_ID)'
                and values['ACTION_TOPIC'] and values['REFINED_TOPIC']
                and flag('--topic') == '$(ACTION_TOPIC)' and flag('--refined-topic') == '$(REFINED_TOPIC)',
                'unexpected stream inputs')
    if app == 'redis-consumer':
        require(flag('--redis-direct-offsets') == 'kafka' and '--redis-direct' in tokens
                and not any(arg.startswith('--redis-recovery') for arg in tokens)
                and probe['identity'] == [expected_run + '-redis-group', values['REFINED_TOPIC']],
                'unsupported Redis offset group')
    else:
        require(any(v['name'] == 'state' and v['persistentVolumeClaim']['claimName'] == 'delta-state'
                    for v in pod['volumes']) and any(v['name'] == 'state' and v['mountPath'] == '/state'
                                                   for v in c['volumeMounts']), 'state volume mismatch')


def same_input(first, second):
    keys = ('RUN_ID', 'KAFKA_BOOTSTRAP_SERVERS', 'ACTION_TOPIC', 'REFINED_TOPIC',
            'DATA06_STARTING_OFFSETS_JSON')
    require(all(first['env'].get(k) == second['env'].get(k) for k in keys),
            'different Kafka inputs for the same release')


def main(workdir, app, deployment, phase):
    root = Path(workdir)

    def load(name):
        return json.loads((root / name).read_bytes())

    docs = yaml.safe_load_all((root / 'rendered').read_bytes())
    desired, = [d for d in docs if d and d['kind'] == 'Deployment' and d['metadata']['name'] == deployment]
    maps = {m['metadata']['name']: m for m in load('maps')['items']}
    run = app if app == 'feedback-bronze-1216' else os.environ['CD_STREAM_RUN_ID']
    probe = load('probe')
    baseline = app + '.baseline'
    image = load('stream-plan')['applications'][app]['images'][app]
    check(app, desired, load('live'), maps, load('jobs')['items'], probe, run, image, phase,
          None if phase == 'before' else load(baseline))
    if phase == 'before':
        if app != 'feedback-bronze-1216':
            for path in root.glob('*.baseline'):
                if path.name != 'feedback-bronze-1216.baseline':
                    same_input(load(path.name), probe)
        (root / baseline).write_text(json.dumps(probe), encoding='utf8')
    print('Stream guard:', app, phase, run, 'positions', probe['positions'])


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        sys.exit('Stream release blocked: ' + (str(exc) if type(exc) is ValueError else type(exc).__name__))
