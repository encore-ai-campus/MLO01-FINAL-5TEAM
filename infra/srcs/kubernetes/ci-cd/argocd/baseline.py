"""One-time CD image inventory. Never synchronize, exec, or manufacture a deployment event."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

import gitops_main
import pending_cd
import release
import rollout
import ci
import recovery
import success
from success import require


def verify(target, row, revision):
    app = release.APP.get(target, target)
    uid = gitops_main.check_app(rollout, app, revision)
    image = row['image']
    if target in release.TEMPLATES or target == 'airflow-worker-release':
        name = release.TEMPLATES.get(target, target)
        docs = rollout.remote('argocd', 'app', 'manifests', app, '--revision', revision)
        matches = [doc['data'] for doc in yaml.safe_load_all(docs) if doc and doc['kind'] == 'ConfigMap'
                   and doc['metadata']['name'] == name and doc['metadata'].get('namespace', 'default') == 'default']
        require(len(matches) == 1 and matches[0] == rollout.get('configmap', name)['data'], 'template drift')
        data = matches[0]
        if target == 'airflow-worker-release':
            require(data['image'] == image and data['gitCommit'] == row['commit'], 'training image drift')
        else:
            key = 'daily-task.yaml' if target == 'airflow-task-release' else 'job.yaml'
            state = rollout.inspect_app(app, {target: image})
            require(state == dict(template=image, checksum=hashlib.sha256(data[key].encode()).hexdigest()),
                    'template changed')
    else:
        desired = rollout.rendered_images(app, revision)
        images, _, _ = rollout.inspect_deploy(app, app, image, desired=desired, probe=False)
        require(images == desired and success.observed(app, {app: images}) == image, 'deployment drift')
    require(uid and uid == gitops_main.check_app(rollout, app, revision), 'Application changed')
    return uid


def inventory(ci_root, revision, head):
    published = success.read(ci_root / 'success.json', 'ci')
    require(published['services'], 'No published services')
    entries, skipped = {}, {}
    for name, row in sorted(published['services'].items()):
        require(name in release.ORDER or name in release.APP, 'Unexpected target')
        if name in release.PENDING or name in published.get('unpublished', {}):
            skipped[name] = 'stream-or-unpublished'
            continue
        try:
            selected = recovery.select(name, 'ci', ci_root, ci.ROOT)
            require(all(selected[k] == row[k] for k in ('commit', 'image', 'build')), 'CI changed')
            uid = verify(name, row, revision)
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError, yaml.YAMLError, subprocess.SubprocessError):
            skipped[name] = 'unverified'
            continue
        entries[name] = dict(success.receipt(row['commit'], row['image']),
                             baseline=dict(gitops_revision=revision, ci_build=row['build'], app_uid=uid))
    return dict(dev=head, gitops=revision, ci_hash=pending_cd.digest(published), services=entries, skipped=skipped)


def initialize(ci_root, cd_root, mode, build, head, main_ref):
    require(not any(os.path.lexists(cd_root / name) for name in ('success.json', pending_cd.PENDING)),
            'CD state already exists or pending')
    revision = main_ref()
    plan = inventory(ci_root, revision, head)
    checksum = pending_cd.digest(plan)
    require(main_ref() == revision, 'GitOps main changed')
    if mode != 'preview':
        require(mode == checksum and plan['services'], 'Empty or changed baseline. Preview again')
        # CI writers lock this same inode exclusively before replacing the ledger.
        with (ci_root / '.lock').open('rb') as lock:
            if os.name == 'posix':
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            else:
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBRLCK, 1)
            require(pending_cd.digest(success.read(ci_root / 'success.json', 'ci')) == plan['ci_hash'],
                    'CI changed since verification')
            success.update(cd_root, 'cd', build, plan['services'], initial_only=True)
    return dict(plan, sha256=checksum, recorded=mode != 'preview', cd_build=build)


def main(mode):
    require(os.getenv('CD_GITOPS_ENABLED') == 'true' and os.getenv('CD_APPLY_ENABLED') == 'false'
            and os.getenv('CD_TRIGGER_ENABLED') == 'false', 'Disable CD first')
    success.require_mount()
    mounts = Path('/proc/self/mountinfo').read_text().splitlines()
    require(any(line.split()[4] == str(pending_cd.CI_ROOT) and 'ro' in line.split()[5].split(',')
                for line in mounts), 'Missing read-only CI volume')
    token = os.environ.pop('GITOPS_READ_TOKEN')

    def main_ref():
        os.environ['GITOPS_READ_TOKEN'] = token
        return ci.fetch_gitops('main-head')

    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    result = initialize(pending_cd.CI_ROOT, success.ROOT, mode, int(os.environ['BUILD_NUMBER']), head, main_ref)
    (success.OUT / 'cd-baseline.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print('CD baseline', len(result['services']), 'verified,', len(result['skipped']), 'excluded,', result['sha256'])


if __name__ == '__main__':
    main(sys.argv[1])
