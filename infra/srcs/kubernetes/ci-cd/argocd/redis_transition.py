"""Offline Redis manifest checks. Never authorize a deployment or change the old ConfigMap."""
import argparse
from copy import deepcopy
from pathlib import Path
import re

import yaml

from runtime_code import LEGACY_IMAGE as LEGACY, LEGACY_DIGEST as OBSERVED, MOUNTS, check_mount, digest, redis_mode, require


APP = 'redis-consumer'
CONFIG = MOUNTS[APP].config
# Approved add operations for the original GitOps layout and the live mount order.
# Keep the original digest so a rollback can still validate its exact overlay.
PATCH_SLOTS = {
    '43dbfc3769351845e0e1d7a363f4379f216ef8924a890a2d3e1f771d4ff768ff': 1,
    '7a66b0edd3f1bfccdf175b7ee1436271da12bfcc9fe78cfa47c4fb8c51128516': 2,
}


def legacy_patch(entry):
    return entry.parent.name == APP and digest(entry.read_bytes()) in PATCH_SLOTS


def prepare(directory, image):
    """Validate the pair before editing the private clone. Return the legacy overlay to retire."""
    entry = directory / 'kustomization.yaml'
    paths = [entry, directory / 'deployment.yaml', directory / 'recovery-watcher.yaml']
    require(all(p.is_file() and p.resolve() == p.absolute() for p in paths), 'redirected Redis manifest')
    doc = deployment(paths[1])
    pod, consumer = validate_consumer(doc)
    watcher = yaml.safe_load(paths[2].read_bytes())
    validate_watcher(watcher, consumer['image'])
    raw = entry.read_bytes()
    spec = yaml.safe_load(raw)
    patches = spec.pop('patches', None)
    require(spec == dict(apiVersion='kustomize.config.k8s.io/v1beta1', kind='Kustomization',
                         resources=['deployment.yaml', 'recovery-watcher.yaml']), 'unexpected Redis resources')
    candidate = deepcopy(doc)
    candidate['spec']['template']['spec']['containers'][0]['image'] = image
    require(redis_mode(candidate['spec']['template']['spec']) == 'image', 'expected native Redis image')
    if not patches:
        require('patches' not in yaml.safe_load(entry.read_bytes()) and redis_mode(pod) == 'image',
                'missing Redis transition overlay')
        return None
    slot = PATCH_SLOTS.get(digest(raw))
    require(directory.name == APP and slot is not None, 'unreviewed Redis transition overlay')
    mount, volume = yaml.safe_load(patches[0]['patch'])
    require(slot <= min(len(consumer['volumeMounts']), len(pod['volumes'])), 'missing Redis mount slot')
    consumer['volumeMounts'].insert(slot, mount['value'])
    pod['volumes'].insert(slot, volume['value'])
    # Structural comparison only. The CD guard independently checks the actual rollback bytes.
    check(doc, candidate, image, OBSERVED)
    return entry


def validate_watcher(doc, image):
    spec = doc['spec']
    require(doc['kind'] == 'Deployment' and doc['metadata']['name'] == 'redis-recovery-watcher'
            and spec['replicas'] == 1 and spec['strategy'] == {'type': 'Recreate'}
            and not spec.get('paused'), 'unexpected Redis recovery fleet')
    pod = spec['template']['spec']
    side, = pod['containers']
    require(side['name'] == 'watcher' and side['image'] == image, 'Redis watcher image mismatch')
    check_mount('redis-recovery-watcher', pod)
    require(not pod.get('initContainers') and not side.get('envFrom')
            and not any(e['name'].startswith('PYTHON') for e in side.get('env', []))
            and pod.get('automountServiceAccountToken') is False, 'unexpected watcher startup')
    claim, = [v for v in pod['volumes'] if 'persistentVolumeClaim' in v]
    require(claim['persistentVolumeClaim'] == dict(claimName='delta-state', readOnly=True)
            and len(pod['volumes']) == len(side['volumeMounts']) == 2
            and dict(name=claim['name'], mountPath='/state', readOnly=True) in side['volumeMounts'],
            'expected read-only Redis recovery state')
    return pod


def validate_consumer(doc):
    spec = doc['spec']
    require(doc['kind'] == 'Deployment' and doc['metadata']['name'] == APP
            and spec['replicas'] == 3 and spec['strategy']['type'] == 'Recreate', 'unexpected Redis fleet')
    pod = spec['template']['spec']
    consumer, = pod['containers']
    require(consumer['name'] == APP and consumer.get('envFrom') == [
        {'configMapRef': {'name': 'redis-consumer-run'}}], 'unexpected Redis environment')
    require(all(e['name'] not in ('DATA06_REDIS_GROUP_ID', 'PYTHONPATH', 'PYTHONHOME')
                for e in consumer['env']), 'unexpected Redis override')
    args = consumer['args']
    require('--redis-direct' in args and not any(a.startswith('--redis-recovery') for a in args),
            'unexpected Redis mode')
    for key, value in (('--run-id', '$(RUN_ID)'), ('--redis-direct-offsets', 'kafka'),
                       ('--topic', '$(ACTION_TOPIC)'), ('--refined-topic', '$(REFINED_TOPIC)')):
        require(args.count(key) == 1 and args[args.index(key)+1:args.index(key)+2] == [value],
                'unexpected Redis input ' + key)
    return pod, consumer


def check(old, candidate, image, mounted):
    """Compare two rendered documents. The candidate image comes from the CI receipt."""
    expected = deepcopy(old)
    pod, consumer = validate_consumer(expected)
    require(consumer['image'] == LEGACY and mounted == OBSERVED, 'unknown legacy Redis pair')
    check_mount(APP, pod)
    require(re.fullmatch(r'seonghyeonjo2/final-project:data06-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}', image)
            and image.split('@')[1] != LEGACY.split('@')[1] and '-38d0e69@' not in image,
            'expected a new digest-pinned data06 image')
    volume, = [v for v in pod['volumes'] if v.get('configMap', {}).get('name') == CONFIG]
    mount, = [m for m in consumer['volumeMounts'] if m['name'] == volume['name']]
    pod['volumes'].remove(volume)
    consumer['volumeMounts'].remove(mount)
    consumer['image'] = image
    for item in consumer['volumeMounts']:
        path = Path(item['mountPath'])
        for filename in ('redis_kafka.py', 'replay_policy.py'):
            require(not (Path('/opt/data06') / filename).is_relative_to(path), 'shadowed Redis module')
    require(candidate == expected, 'only the Redis image and legacy code mount may change')


def deployment(path):
    doc, = [d for d in yaml.safe_load_all(path.read_bytes()) if d and d['kind'] == 'Deployment'
            and d['metadata']['name'] == APP]
    return doc


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('old', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--image', required=True)
    parser.add_argument('--mounted-sha256', required=True)
    args = parser.parse_args()
    try:
        check(deployment(args.old), deployment(args.candidate), args.image, args.mounted_sha256)
    except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError):
        parser.exit(1, 'Redis transition comparison failed\n')
    print('Redis manifest comparison passed. Runtime and offset verification still required.')
