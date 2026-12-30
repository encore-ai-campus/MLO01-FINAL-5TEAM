"""One-time CD image inventory. Never synchronize, exec, or manufacture a deployment event."""
import hashlib
import json
import os
import re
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

WEB = {'frontend': 'web', 'backend': 'api'}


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


def ancestor(commit, head):
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', commit, head], cwd=ci.ROOT)
    require(result.returncode in (0, 1), 'Cannot verify commit ancestry')
    return result.returncode == 0


def live_image(name, revision, head):
    desired = rollout.rendered_images(name, revision)
    image = success.observed(name, {name: desired})
    match = success.IMAGE.fullmatch(image)
    require(match and re.fullmatch(WEB[name] + '-sha-[0-9a-f]{7}', match[1]), 'Invalid release image')
    short = match[1][-7:]
    matches = subprocess.check_output(['git', 'rev-parse', '--disambiguate=' + short],
                                      cwd=ci.ROOT, text=True).splitlines()
    require(len(matches) == 1 and matches[0].startswith(short), 'Missing or ambiguous image commit')
    row = success.receipt(matches[0], image, WEB[name])
    require(ancestor(row['commit'], head), 'Image commit outside dev')
    return row


def ci_relation(published, live):
    old, current = published['commit'], live['commit']
    if old == current:
        require(published['image'] == live['image'], 'Different digest for the same source commit')
        return 'identical'
    if ancestor(old, current):
        return 'older'
    require(ancestor(current, old), 'Diverged CI and live commits')
    return 'pending'


def web_inventory(ci_root, revision, head):
    """Adopt only the two live web workloads. Neither image needs a fabricated CI build."""
    published = success.read(ci_root / 'success.json', 'ci')
    entries = {}
    for name in WEB:
        require(name in published['services'] and name not in published.get('unpublished', {}),
                'Missing or unpublished CI receipt for ' + name)
        row = published['services'][name]
        selected = recovery.select(name, 'ci', ci_root, ci.ROOT)
        require(all(selected[k] == row[k] for k in ('commit', 'image', 'build')), 'CI changed')
        initial_uid = gitops_main.check_app(rollout, name, revision)
        live = live_image(name, revision, head)
        relation = ci_relation(row, live)
        uid = verify(name, live, revision)
        require(uid == initial_uid, 'Application changed')
        compared = dict(build=row['build'], commit=row['commit'], digest=row['digest'], relation=relation)
        entries[name] = dict(live, baseline=dict(source='gitops-live', gitops_revision=revision,
                                                 app_uid=uid, compared_ci=compared))
    skipped = {name: 'outside-web' for name in published['services'] if name not in WEB}
    return dict(dev=head, gitops=revision, ci_hash=pending_cd.digest(published), services=entries, skipped=skipped)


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
    web = mode.startswith('web-')
    inspect = web_inventory if web else inventory
    plan = inspect(ci_root, revision, head)
    preview = mode in ('preview', 'web-preview')
    checksum = pending_cd.digest(plan)
    require(main_ref() == revision, 'GitOps main changed')
    approval = 'web-' + checksum if web else checksum
    if not preview:
        require(mode == approval and plan['services'], 'Empty or changed baseline. Preview again')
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
    return dict(plan, sha256=checksum, recorded=not preview, cd_build=build, approval=approval)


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
    import manual_sync
    args = pending_cd.CI_ROOT, success.ROOT, mode, int(os.environ['BUILD_NUMBER'])
    if mode.startswith('manual-'):
        require(head == pending_cd.dev(), 'Check out current dev before manual inventory')
        result = manual_sync.reconcile(*args, (head, main_ref))
    else:
        result = initialize(*args, head, main_ref)
    (success.OUT / 'cd-baseline.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print('CD baseline', len(result['services']), 'verified,', len(result['skipped']), 'excluded,', result['approval'])


if __name__ == '__main__':
    main(sys.argv[1])
