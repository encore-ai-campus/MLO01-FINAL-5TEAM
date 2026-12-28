"""Select one trusted CI source or CD image, never a user-supplied revision."""
import argparse
import json
from pathlib import Path
import re
import subprocess

import yaml

import ci
import success


def select(target, phase, root, repo):
    if not re.fullmatch('[a-z0-9-]+', target):
        raise ValueError('Expected one deployment target')
    rules = yaml.safe_load(Path(__file__).with_name('services.yaml').read_bytes())['pipelines']
    matches = [(job, spec['image']) for job, spec in rules.items()
               if target in spec['targets'] or target in spec.get('optional_targets', {})]
    if len(matches) != 1 or matches[0][0] not in ci.PIPELINES:
        raise ValueError('Unknown or ambiguous service')
    job, role = matches[0]
    row = success.read(root / 'success.json', phase)['services'].get(target)
    if not row:
        raise ValueError('No successful version for this service')
    commit, image = row['commit'], row['image']
    if phase == 'ci':
        success.receipt(commit, image, role)
    elif not re.fullmatch(re.escape(ci.REPO + ':' + role + '-sha-') +
                          ('[0-9a-f]{40}' if role == 'ml-train' else '[0-9a-f]{7}') +
                          r'@sha256:[0-9a-f]{64}', image):
        raise ValueError('Wrong deployed image role')
    subprocess.run(['git', 'merge-base', '--is-ancestor', commit, 'HEAD'], cwd=repo, check=True)
    return dict(target=target, job=job, commit=commit, image=image, build=row['build'])


def candidate(target, head, root, repo):
    record = select(target, 'cd', root, repo)
    # CD keeps current dev manifests. Only the image override comes from the last deployment.
    return dict(schema=1, commit=head, images={}, manifests=[], redeploy=record)


def validate(request, target, enabled, root, repo):
    if not target or not enabled:
        raise ValueError('Manual redeployment disabled')
    success.require_mount()
    expected = candidate(target, request['commit'], root, repo)
    if request != expected:
        raise ValueError('Redeployment receipt changed')
    return expected['redeploy']


def rebuild(target, root, repo, out):
    record = select(target, 'ci', root, repo)
    commit = record['commit']
    subprocess.run(['git', 'archive', '--format=tar', '--output=' + str((out / 'rebuild.tar').resolve()),
                    commit], cwd=repo, check=True)
    tag = 'team5-rebuild-local:' + record['image'].split(':', 1)[1].split('@')[0]
    for name, value in [('job', record['job']), ('revision', commit), ('tag', tag)]:
        (out / name).write_text(value, encoding='ascii')
    return dict(record, localTag=tag)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['rebuild', 'redeploy'])
    parser.add_argument('target')
    args = parser.parse_args()
    success.require_mount()
    out = success.OUT
    out.mkdir(exist_ok=True)
    if args.mode == 'rebuild':
        result = rebuild(args.target, success.ROOT, ci.ROOT, out)
        name = 'rebuild.json'
    else:
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, cwd=ci.ROOT).strip()
        result = candidate(args.target, head, success.ROOT, ci.ROOT)
        name = 'candidate.json'
    (out / name).write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
