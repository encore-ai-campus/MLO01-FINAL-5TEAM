"""Preview image-only changes against a pinned deploy commit, without writing Git refs."""
import argparse
from copy import deepcopy
import difflib
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml

import release


def git(*args):
    return subprocess.check_output(['git', *args], cwd=release.ROOT).decode('utf-8')


def field(obj, key):
    return obj[int(key)] if isinstance(obj, list) else obj[key]


def render(source, target, operations):
    """Edit scalar spans only. Reject changed slots, aliases and unintended YAML changes."""
    document = yaml.safe_load(source)
    if (document['kind'], document['metadata']['name']) != (target['kind'], target['name']):
        raise ValueError('unexpected resource in deploy branch')
    expected = deepcopy(document)
    tree = yaml.compose(source)
    edits = []
    for operation in operations:
        path = operation['path'].split('/')[1:]
        obj, node = expected, tree
        for key in path[:-1]:
            obj = field(obj, key)
            node = child(node, key)
        key = path[-1]
        value = operation['value']
        if operation['op'] == 'test':
            if obj[key] != value:
                raise ValueError('container layout changed')
            continue
        if operation['op'] != 'replace' or key not in ('image', 'gitCommit'):
            raise ValueError('unsupported GitOps operation')
        scalar = child(node, key)
        if not isinstance(scalar, yaml.ScalarNode) or not isinstance(obj[key], str):
            raise ValueError('expected string scalar')
        if key == 'image' and not obj[key].startswith(release.images.REPO + ':'):
            raise ValueError('unexpected previous image repository')
        if obj[key] != value:
            edits.append((scalar.start_mark.index, scalar.end_mark.index, json.dumps(value)))
            obj[key] = value
    for start, end, replacement in sorted(edits, reverse=True):
        source = source[:start] + replacement + source[end:]
    if yaml.safe_load(source) != expected:
        raise ValueError('unexpected changes in rendered manifest')
    return source


def child(node, key):
    if isinstance(node, yaml.SequenceNode):
        return node.value[int(key)]
    matches = [value for name, value in node.value if name.value == key]
    if len(matches) != 1:
        raise ValueError('missing or duplicate YAML field')
    return matches[0]


def preview(candidate, base):
    if 'gitops_revision' in candidate:
        raise ValueError('GitOps main candidates require gitops_main, not the legacy deploy branch')
    if not re.fullmatch('[0-9a-f]{40}', base):
        raise ValueError('expected full deploy commit')
    if candidate['commit'] != git('rev-parse', 'HEAD').strip():
        raise ValueError('candidate and CI checkout differ')
    if (not candidate['images'] or candidate['manifests'] or 'redeploy' in candidate
            or set(candidate['images']) - {'web', 'api', 'conversion-worker', 'ml-train'}):
        raise ValueError('only web, api, conversion-worker and ml-train image-only candidates are supported')
    plan = release.build_plan(candidate, feedback=False)
    changes = []
    for name, app in plan['applications'].items():
        if app['action'] != 'sync' or name not in (
                'frontend', 'backend', 'cart-worker', 'conversion-request-worker', 'airflow'):
            raise ValueError('unsupported application')
        filename = 'worker-release.yaml' if name == 'airflow' else 'deployment.yaml'
        path = f'infra/srcs/kubernetes/{name}/{filename}'
        original = git('show', f'{base}:{path}')
        updated = original
        for service, image in app['images'].items():
            for target, operations in release.updates(service, image):
                updated = render(updated, target, operations)
        changes.extend(difflib.unified_diff(original.splitlines(True), updated.splitlines(True),
                                            'a/' + path, 'b/' + path))
    return ''.join(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--bootstrap-base', help='explicit initial snapshot before deploy exists')
    args = parser.parse_args()
    candidate = json.loads(args.candidate.read_bytes(), object_pairs_hook=release.unique)
    base = args.bootstrap_base or git('rev-parse', '--verify', 'refs/heads/deploy^{commit}').strip()
    patch = preview(candidate, base)
    print(json.dumps({'branch': 'deploy', 'base': base, 'commit': candidate['commit'],
                      'bootstrap': bool(args.bootstrap_base), 'patch': patch}, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, TypeError, IndexError, OSError, subprocess.CalledProcessError,
            yaml.YAMLError) as exc:
        sys.exit(f'GitOps preview refused: {exc}')
