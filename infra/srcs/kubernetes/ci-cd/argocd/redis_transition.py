"""Offline Redis manifest checks. Never authorize a deployment or change the old ConfigMap."""
import argparse
from copy import deepcopy
from pathlib import Path
import re

import yaml

from runtime_code import LEGACY_IMAGE as LEGACY, LEGACY_DIGEST as OBSERVED, MOUNTS, check_mount, digest, redis_mode, require


APP = 'redis-consumer'
CONFIG = MOUNTS[APP].config
# Pin the two local add operations. Never accept arbitrary patches from the deployment repo.
PATCH_SHA = '43dbfc3769351845e0e1d7a363f4379f216ef8924a890a2d3e1f771d4ff768ff'


def legacy_patch(entry):
    return entry.parent.name == APP and digest(entry.read_bytes()) == PATCH_SHA


def prepare(directory, image):
    """Validate the pair before editing the private clone. Return the legacy overlay to retire."""
    entry = directory / 'kustomization.yaml'
    paths = [entry, directory / 'deployment.yaml', directory / 'recovery-watcher.yaml']
    require(all(p.is_file() and p.resolve() == p.absolute() for p in paths), 'redirected Redis manifest')
    doc = deployment(paths[1])
    pod, consumer = validate_consumer(doc)
    watcher = yaml.safe_load(paths[2].read_bytes())
    side, = watcher['spec']['template']['spec']['containers']
    require(side['image'] == consumer['image'], 'Redis watcher image mismatch')
    spec = yaml.safe_load(entry.read_bytes())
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
    require(legacy_patch(entry), 'unreviewed Redis transition overlay')
    mount, volume = yaml.safe_load(patches[0]['patch'])
    consumer['volumeMounts'].insert(1, mount['value'])
    pod['volumes'].insert(1, volume['value'])
    # Structural comparison only. The CD guard independently checks the actual rollback bytes.
    check(doc, candidate, image, OBSERVED)
    return entry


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
