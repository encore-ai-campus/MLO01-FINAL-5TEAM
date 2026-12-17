"""Validate CI receipts and build version-guarded Argo CD patches offline."""
import json
from pathlib import Path
import re
import sys

import airflow_policy

REPO = 'seonghyeonjo2/final-project'
BASE = '/spec/source/kustomize'
# Application -> CI image key, candidate target, tag commit length.
ROLES = {
    'frontend': ('web', 'frontend', 7),
    'backend': ('api', 'backend', 7),
    'airflow': ('ml-train', 'airflow-worker-release', 40),
}
CONTAINERS = {
    'frontend': [('initContainers/0', 'copy-static'), ('containers/1', 'django')],
    'backend': [('containers/0', 'fastapi')],
}


def image_commit(name, image):
    role, _, length = ROLES[name]
    pattern = rf'{REPO}:{role}-sha-([0-9a-f]{{{length}}})@sha256:[0-9a-f]{{64}}'
    match = re.fullmatch(pattern, image)
    if not match:
        raise ValueError('expected a digest-pinned CI image for ' + name)
    return match[1]


def candidate_image(name, candidate):
    role, target, length = ROLES[name]
    commit = candidate['commit']
    if type(candidate['schema']) is not int or candidate['schema'] != 1 or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('invalid candidate schema or commit')
    entry = candidate['images'][role]
    if not isinstance(entry['targets'], list) or target not in entry['targets']:
        raise ValueError('target missing from candidate')
    if image_commit(name, entry['image']) != commit[:length]:
        raise ValueError('image tag differs from candidate commit')
    return entry['image']


def manifest_patch(name, image):
    commit = image_commit(name, image)
    if name == 'airflow':
        return {'kind': 'ConfigMap', 'name': 'airflow-worker-release'}, [
            {'op': 'replace', 'path': '/data/image', 'value': image},
            {'op': 'replace', 'path': '/data/gitCommit', 'value': commit},
        ]

    # Test each slot so a changed layout fails rendering before it can update a sidecar.
    operations = []
    for slot, container in CONTAINERS[name]:
        path = '/spec/template/spec/' + slot
        operations.extend([
            {'op': 'test', 'path': path + '/name', 'value': container},
            {'op': 'replace', 'path': path + '/image', 'value': image},
        ])
    return {'kind': 'Deployment', 'name': name}, operations


def legacy_image_ops(name, images):
    # A former --kustomize-image override would run after the workload patch.
    # Remove only the known override for this exact service, in the same CAS.
    role, _, length = ROLES[name]
    pattern = rf'{REPO}:{role}-sha-[0-9a-f]{{{length}}}(?:@sha256:[0-9a-f]{{64}})?'
    ops = []
    for index, value in enumerate(images):
        original, sep, replacement = value.partition('=')
        if re.split('[:@]', original, maxsplit=1)[0] != REPO:
            continue
        if ops or (sep and original != REPO) or not re.fullmatch(pattern, replacement if sep else value):
            raise ValueError('ambiguous Kustomize image override')
        ops.append({'op': 'remove', 'path': f'{BASE}/images/{index}'})
    return ops


def application_patch(app, name, image):
    target, changes = manifest_patch(name, image)
    meta, source = app['metadata'], app['spec']['source']
    if meta['name'] != name or meta['namespace'] != 'argocd':
        raise ValueError('unexpected application')
    if (source.get('targetRevision') != 'dev' or source.get('path') != 'infra/srcs/kubernetes/' + name
            or source.get('repoURL') != 'https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git'):
        raise ValueError('unexpected application source')
    if name == 'airflow':
        airflow_policy.check_application(app['spec'])
        # The metadata probe runs in the local cluster's default namespace.
        dest = app['spec']['destination']
        if (dest.get('server') != 'https://kubernetes.default.svc' or dest.get('namespace') != 'default'
                or dest.get('name') or app.get('operation')):
            raise ValueError('unexpected Airflow destination or another sync in progress')
    version = meta['resourceVersion']
    if not isinstance(version, str) or not re.fullmatch('[0-9]+', version):
        raise ValueError('missing resourceVersion')

    # No untrusted patch content is copied into the remote command.
    ops = [{'op': 'test', 'path': '/metadata/resourceVersion', 'value': version}]
    payload = json.dumps(changes, separators=(',', ':'))
    entry = {'target': target, 'patch': payload}
    kustomize = source.get('kustomize')
    if kustomize is None:
        ops.append({'op': 'add', 'path': BASE, 'value': {'patches': [entry]}})
        return ops
    if name in CONTAINERS:
        ops.extend(legacy_image_ops(name, kustomize.get('images', [])))
    patches = kustomize.get('patches')
    if patches is None:
        ops.append({'op': 'add', 'path': BASE + '/patches', 'value': [entry]})
        return ops
    if not isinstance(patches, list):
        raise ValueError('invalid patches')
    indices = [i for i, p in enumerate(patches)
               if (p.get('target') or {}).get('name') == target['name']]
    if not indices:
        ops.append({'op': 'add', 'path': BASE + '/patches/-', 'value': entry})
        return ops
    if len(indices) != 1:
        raise ValueError('duplicate release patches')
    index = indices[0]
    existing = patches[index]
    if existing['target'] != target:
        raise ValueError('unexpected release target')
    current = json.loads(existing['patch'])

    # Do not overwrite a custom patch with unrelated fields, paths or guards.
    def shape(items):
        return [(op['op'], op['path'], op['value'] if op['op'] == 'test' else None)
                for op in items]

    if (not isinstance(current, list) or any(set(op) != {'op', 'path', 'value'} for op in current)
            or shape(current) != shape(changes)):
        raise ValueError('unexpected release operations')
    ops.append({'op': 'replace', 'path': f'{BASE}/patches/{index}/patch', 'value': payload})
    return ops


def main(action, name, *args):
    if action == 'resolve':
        if len(args) == 2 and args[0] == '--candidate':
            print(candidate_image(name, json.loads(Path(args[1]).read_text(encoding='utf8'))))
        else:
            image, = args
            image_commit(name, image)
            print(image)
    elif action == 'patch':
        image, = args
        print(json.dumps(application_patch(json.load(sys.stdin), name, image), separators=(',', ':')))
    else:
        raise ValueError('unknown action')


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, OSError) as exc:
        sys.exit(f'Release rejected: {exc}')
