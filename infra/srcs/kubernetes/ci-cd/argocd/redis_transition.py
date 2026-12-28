"""Offline comparison only. Never authorize a deployment or change the old ConfigMap."""
import argparse
from copy import deepcopy
from pathlib import Path
import re

import yaml

from runtime_code import MOUNTS, check_mount, require


APP = 'redis-consumer'
CONFIG = MOUNTS[APP].config
LEGACY = ('seonghyeonjo2/final-project:data06-sha-38d0e69@sha256:'
          '1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c')
# Observation for identifying the old pair only. Never accepted as a CD source digest.
OBSERVED = 'e8a80e59a22ff7e161ccd9f9c47627426e825301877886ba40bab631519a16eb'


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
