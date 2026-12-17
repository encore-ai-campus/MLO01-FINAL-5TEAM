"""Build an atomic Argo CD JSON Patch. No network calls or credentials here."""
import json
import re
import sys

IMAGE = re.compile(r'seonghyeonjo2/final-project:ml-train-sha-([0-9a-f]{40})')
TARGET = {'kind': 'ConfigMap', 'name': 'airflow-worker-release'}
BASE = '/spec/source/kustomize'


def release_patch(app, image):
    match = IMAGE.fullmatch(image)
    meta, source = app['metadata'], app['spec']['source']
    if not match or meta['name'] != 'airflow' or meta['namespace'] != 'argocd':
        raise ValueError('unexpected application or image')
    if (source.get('targetRevision') != 'dev' or source.get('path') != 'infra/srcs/kubernetes/airflow'
            or source.get('repoURL') != 'https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git'):
        raise ValueError('unexpected Airflow source')
    version = meta['resourceVersion']
    if not isinstance(version, str) or not version.isdecimal():
        raise ValueError('missing resourceVersion')

    # Only data derived from the validated image and numeric positions goes to the shell.
    ops = [{'op': 'test', 'path': '/metadata/resourceVersion', 'value': version}]
    values = {'/data/image': image, '/data/gitCommit': match[1]}
    payload = json.dumps([{'op': 'replace', 'path': key, 'value': value}
                          for key, value in values.items()], separators=(',', ':'))
    entry = {'target': TARGET, 'patch': payload}
    kustomize = source.get('kustomize')
    if kustomize is None:
        ops.append({'op': 'add', 'path': BASE, 'value': {'patches': [entry]}})
        return ops
    patches = kustomize.get('patches')
    if patches is None:
        ops.append({'op': 'add', 'path': BASE + '/patches', 'value': [entry]})
        return ops
    if not isinstance(patches, list):
        raise ValueError('invalid patches')
    indices = [i for i, p in enumerate(patches)
               if (p.get('target') or {}).get('name') == TARGET['name']]
    if not indices:
        ops.append({'op': 'add', 'path': BASE + '/patches/-', 'value': entry})
        return ops
    if len(indices) != 1:
        raise ValueError('duplicate release patches')
    index = indices[0]
    existing = patches[index]
    if existing['target'].get('kind') != 'ConfigMap':
        raise ValueError('unexpected release target')
    # Refuse to replace a custom patch that also owns unrelated keys.
    current = json.loads(existing['patch'])
    if (not isinstance(current, list) or len(current) != 2
            or {op['path'] for op in current} != set(values)
            or any(op['op'] != 'replace' for op in current)):
        raise ValueError('unexpected release operations')
    ops.append({'op': 'replace', 'path': f'{BASE}/patches/{index}/patch', 'value': payload})
    return ops


if __name__ == '__main__':
    try:
        print(json.dumps(release_patch(json.load(sys.stdin), sys.argv[1]), separators=(',', ':')))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        sys.exit('Airflow release rejected. Check the dev source and worker release patch.')
